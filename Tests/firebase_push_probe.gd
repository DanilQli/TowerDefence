extends SceneTree
## Проба облачного сохранения в Firebase при явном входе (новая модель
## триггеров): автоматика после локальных изменений пишет ТОЛЬКО на игровой
## сервер и Firebase не трогает; снимок в users/{uid} уходит только полной
## записью при явном входе/смене аккаунта (здесь — напрямую через
## _push_firestore, который вызывает FULL-путь после успеха сервера) и
## читается обратно как источник при пустом сервере.
## Узел Firebase подменяется фейком — сеть для Firestore не нужна;
## серверный push идёт как раньше против живого шлюза (токен фейковый).
## Запуск: godot --headless --path . -s Tests/firebase_push_probe.gd

class FakeCollection:
	extends RefCounted
	var updates: int = 0
	var last_fields: Dictionary = {}
	var last_doc_name: String = ""
	var stored: Dictionary = {}
	# FirestoreDocument is a Node; fake documents need explicit ownership.
	var documents: Array[Node] = []

	func update(document) -> Variant:
		if document is Node and not documents.has(document):
			documents.append(document)
		await Engine.get_main_loop().process_frame
		# Как настоящий Firestore: пустое имя документа =400 «lacks "/"» —
		# update() строит URL .../documents/users без /{uid} и пишет не туда.
		if str(document.doc_name).is_empty():
			return null
		updates += 1
		last_doc_name = str(document.doc_name)
		var plain := {}
		for key in document.keys():
			plain[key] = Utilities.from_firebase_type(document.document[key])
		last_fields = plain
		stored = plain.duplicate()
		return {"name": "users/probe"}

	func get_doc(document_id: String, _from_cache: bool = false, _is_listener: bool = false) -> Variant:
		await Engine.get_main_loop().process_frame
		if stored.is_empty():
			return null
		var fields := {}
		for key in stored:
			fields[key] = Utilities.to_firebase_type(stored[key])
		# load() вместо статического FirestoreDocument — не тянем цепочку
		# компиляции аддона до регистрации автозагрузок.
		var doc_script: Script = load("res://addons/godot-firebase/firestore/firestore_document.gd")
		var document = doc_script.new({"fields": fields, "name": "users/" + document_id})
		if document is Node:
			documents.append(document)
		return document

	func free_documents() -> void:
		for document in documents:
			if is_instance_valid(document):
				document.free()
		documents.clear()


class FakeFs:
	extends RefCounted
	var col := FakeCollection.new()

	func collection(_path: String) -> FakeCollection:
		return col


class FakePlugin:
	extends Node
	var auth: Dictionary = {}


const _WAIT := 60.0

func _init() -> void:
	_run.call_deferred()

func _run() -> void:
	await process_frame
	await process_frame
	var auth: Node = root.get_node_or_null("AuthService")
	var ps: Node = root.get_node_or_null("ProgressSync")
	if auth == null or ps == null:
		print("PROBE FAIL: autoloads missing")
		quit(1)
		return
	# Гостевая анонимная сессия — худший случай из жалобы.
	var uid := "probe_firebase_uid_1"
	auth.is_authenticated = true
	auth.is_guest = true
	auth.current_user = {"uid": uid, "is_registered": false}
	var plug := FakePlugin.new()
	plug.auth = {"idtoken": "fake_token_for_probe", "localid": uid, "userid": uid}
	auth._plugin_auth = plug
	var fake_fs := FakeFs.new()
	ps._fs_collection_override = fake_fs
	# 1) Поля снимка: полный JSON с деньгами/алмазами.
	var fields: Dictionary = ps.fs_progress_fields()
	if str(fields.get("uid", "")) != uid:
		print("PROBE FAIL: fs_progress_fields uid=%s" % str(fields.get("uid")))
		quit(1)
		return
	var decoded: Variant = JSON.parse_string(str(fields.get("progress", "")))
	if not (decoded is Dictionary) or not (decoded as Dictionary).has("Resources"):
		print("PROBE FAIL: progress без Resources")
		quit(1)
		return
	if int(fields.get("progress_updated_at", 0)) <= 0:
		print("PROBE FAIL: progress_updated_at")
		quit(1)
		return
	# 2) Автоматика: mark_dirty/flush_now уходят только на игровой сервер.
	# Firebase при этом не должен быть тронут вообще (новая модель триггеров).
	var fs_sent_before_auto: int = int(ps.fs_pushes_sent)
	var updates_before_auto: int = int(fake_fs.col.updates)
	ps.mark_dirty()
	ps.flush_now()
	var waited := 0.0
	while waited < _WAIT:
		if int(ps.cloud_push_failures) >= 1 or int(ps.pushes_sent) >= 1:
			break
		await create_timer(0.5).timeout
		waited += 0.5
	if int(ps.cloud_push_failures) < 1 and int(ps.pushes_sent) < 1:
		print("PROBE FAIL: автоматика не attempted сервер (failures=%d sent=%d)" % [
			int(ps.cloud_push_failures), int(ps.pushes_sent)])
		quit(1)
		return
	if int(ps.fs_pushes_sent) != fs_sent_before_auto or int(fake_fs.col.updates) != updates_before_auto:
		print("PROBE FAIL: автоматика записала в Firebase (sent=%d updates=%d)" % [
			int(ps.fs_pushes_sent), int(fake_fs.col.updates)])
		quit(1)
		return
	# 2b) Полная запись при явном входе: _push_firestore пишет снимок в
	# users/{uid} корректными полями и именем документа. (Серверный успех
	# FULL-пути здесь подменяется прямым вызовом — сама запись Firebase
	# проверяется как есть; порядок «сервер сначала» покрыт sync_edge.)
	var fw_ok: bool = await ps._push_firestore(uid, int(ps.session_generation))
	if not fw_ok or int(ps.fs_pushes_sent) < 1 or int(fake_fs.col.updates) < 1:
		print("PROBE FAIL: Firebase push не выполнен (ok=%s sent=%d updates=%d)" % [
			str(fw_ok), int(ps.fs_pushes_sent), int(fake_fs.col.updates)])
		quit(1)
		return
	if str(fake_fs.col.last_fields.get("uid", "")) != uid:
		print("PROBE FAIL: в Firebase ушёл чужой uid: got=%s want=%s keys=%s" % [
			str(fake_fs.col.last_fields.get("uid", "<нет>")), uid,
			str(fake_fs.col.last_fields.keys())])
		quit(1)
		return
	if str(fake_fs.col.last_doc_name) != uid:
		print("PROBE FAIL: у документа пустое/чужое имя (URL без /{uid}): got=%s want=%s" % [
			str(fake_fs.col.last_doc_name), uid])
		quit(1)
		return
	var back: Variant = JSON.parse_string(str(fake_fs.col.last_fields.get("progress", "")))
	if not (back is Dictionary) or not (back as Dictionary).has("Resources"):
		print("PROBE FAIL: сохранённый progress без Resources")
		quit(1)
		return
	# 3) Обратное чтение: пустой сервер → Firebase как источник снимка.
	var state: Dictionary = await ps._fs_load_state(uid)
	if not bool(state.get("ok", false)):
		print("PROBE FAIL: _fs_load_state не подтвердил облако")
		quit(1)
		return
	var state_payload: Dictionary = state.get("payload", {})
	if state_payload.is_empty() or not state_payload.has("Resources"):
		print("PROBE FAIL: _fs_load_state не вернул снимок")
		quit(1)
		return
	if bool(ps.fs_push_pending):
		print("PROBE FAIL: fs_push_pending остался true")
		quit(1)
		return
	# 3b) Два облачных канала: проверяем выбор снимка и флаги доталкивания.
	# Эти случаи не касаются живого аккаунта и выполняются на простых payload.
	var old_payload: Dictionary = {"Resources": {"money": 100, "diamond": 1}}
	var new_payload: Dictionary = {"Resources": {"money": 200, "diamond": 2}}
	var server_old: Dictionary = {"ok": true, "data": {"payload": old_payload, "revision": 1, "updated_at": 100}}
	var server_new: Dictionary = {"ok": true, "data": {"payload": new_payload, "revision": 2, "updated_at": 300}}
	var server_tie: Dictionary = server_old.duplicate(true)
	server_tie["data"]["updated_at"] = 200
	var fs_old: Dictionary = {"ok": true, "payload": old_payload, "updated_at": 100}
	var fs_new: Dictionary = {"ok": true, "payload": new_payload, "updated_at": 200}
	var fs_empty: Dictionary = {"ok": true, "payload": {}, "updated_at": 0}
	var server_down: Dictionary = {"ok": false, "error": "network_error_test"}
	var source_ok := true
	# Firebase новее сервера: снимок Firebase, серверный канал нужно обновить.
	if not _check_cloud_source_case(ps, server_old, fs_new, 200, true, false, "firebase_newer"):
		source_ok = false
	# Сервер новее Firebase: останется серверный снимок, Firebase доталкиваем.
	if not _check_cloud_source_case(ps, server_new, fs_old, 200, false, true, "server_newer"):
		source_ok = false
	# Равные метки и разные данные: Firebase имеет приоритет, не теряем его снапшот.
	if not _check_cloud_source_case(ps, server_tie, fs_new, 200, true, false, "equal_stamps"):
		source_ok = false
	# Пустой прогресс в существующем users/{uid}: заполняем Firebase серверным снимком.
	if not _check_cloud_source_case(ps, server_old, fs_empty, 100, false, true, "empty_firebase"):
		source_ok = false
	# Сервер недоступен: Firebase остаётся источником, серверный push обязателен.
	if not _check_cloud_source_case(ps, server_down, fs_new, 200, true, false, "server_down"):
		source_ok = false
	# Одинаковые снимки не должны вызывать лишних записей в любой канал.
	if not _check_cloud_source_case(ps, server_old, fs_old, 100, false, false, "same_snapshot"):
		source_ok = false
	if not source_ok:
		quit(1)
		return
	print("FIREBASE_SOURCES OK firebase_newer=1 server_newer=1 equal_stamps=1 empty_firebase=1 server_down=1 same_snapshot=1")

	# 4) Логика окна выбора: расхождение локального и облачного → диалог,
	#    совпадение → без окна («каждый раз при входе, если расхождение»).
	var local_now: Dictionary = ps.collect()
	var modified: Dictionary = local_now.duplicate(true)
	if modified.has("Resources") and modified["Resources"] is Dictionary:
		modified["Resources"]["money"] = int(modified["Resources"].get("money", 0)) + 777
	else:
		print("PROBE FAIL: collect() без Resources — проверить окно нельзя")
		quit(1)
		return
	if not bool(ps.should_ask_source(local_now, modified)):
		print("PROBE FAIL: расхождение local/cloud не детектится")
		quit(1)
		return
	if bool(ps.should_ask_source(local_now, local_now)):
		print("PROBE FAIL: ложное расхождение при одинаковом прогрессе")
		quit(1)
		return
	# 5) cloud_read_blocked больше не останавливает автоматику: серверный CAS
	#    по ревизии не даст затереть чужой снимок (revision_conflict → слияние),
	#    а Firebase автоматика не трогает в любом случае.
	# Даём фоновым попыткам (стартовая автоматика при загрузке) завершиться:
	# замер счётчиков — только в тишине, иначе чужая попытка попадёт в окно.
	while bool(ps._busy):
		await create_timer(0.25).timeout
	await create_timer(2.0).timeout
	var sent_before: int = int(ps.fs_pushes_sent)
	var failures_before: int = int(ps.cloud_push_failures)
	var pushes_before: int = int(ps.pushes_sent)
	ps.cloud_read_blocked = true
	ps.mark_dirty()
	ps.flush_now()
	# Автоматика обязана попытаться уйти на сервер и в заблокированном
	# состоянии (фейковый токен → unauthorized ниже), но Firebase не трогать.
	var waited3 := 0.0
	while waited3 < 30.0:
		if int(ps.cloud_push_failures) > failures_before or int(ps.pushes_sent) > pushes_before:
			break
		await create_timer(1.0).timeout
		waited3 += 1.0
	if int(ps.cloud_push_failures) <= failures_before and int(ps.pushes_sent) <= pushes_before:
		print("PROBE FAIL: при cloud_read_blocked автоматика не attempted сервер")
		quit(1)
		return
	if int(ps.fs_pushes_sent) != sent_before:
		print("PROBE FAIL: автоматика записала в Firebase")
		quit(1)
		return
	if not bool(ps.cloud_read_blocked):
		print("PROBE FAIL: push не должен снимать cloud_read_blocked сам")
		quit(1)
		return
	print("FIREBASE_PUSH OK uid_gate=1 write=1 read=1 ask_logic=1 blocked_auto_attempt=1 server_push_attempted=1 fs_sent=%d" % int(ps.fs_pushes_sent))
	fake_fs.col.free_documents()
	ps._fs_collection_override = null
	auth._plugin_auth = null
	plug.free()
	await process_frame
	quit(0)


func _check_cloud_source_case(ps: Node, server_reply: Dictionary, fs_state: Dictionary,
		expected_money: int, want_server_push: bool, want_fs_push: bool, label: String) -> bool:
	var result: Dictionary = ps._combine_cloud_sources(server_reply, fs_state)
	var payload_value: Variant = result.get("payload", {})
	var payload: Dictionary = payload_value if payload_value is Dictionary else {}
	var resources_value: Variant = payload.get("Resources", {})
	var resources: Dictionary = resources_value if resources_value is Dictionary else {}
	var valid := int(resources.get("money", -1)) == expected_money
	valid = valid and bool(result.get("server_needs_push", false)) == want_server_push
	valid = valid and bool(result.get("fs_needs_push", false)) == want_fs_push
	if not valid:
		print("PROBE FAIL: cloud source case ", label, " result=", result)
	return valid
