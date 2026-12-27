extends SceneTree
## Враждебная проба НОВОЙ модели триггеров синхронизации (декабрь 2026):
## автоматика пишет только на игровой сервер (AlwaysData) и немедленно;
## Firebase — только кнопка ручной загрузки и явный вход/смена аккаунта.
## Проба ломает эту модель штормами, конфликтами ревизий, сменой аккаунта
## на лету, битыми ответами сервера/Firestore и офлайн-флапами.
## Инварианты: автоматика НИКОГДА не пишет в Firebase; нет бесконечных
## циклов; нет SCRIPT ERROR; локальный сейв не теряется и не откатывается
## чужим завершённым запросом.
## Запуск: godot --headless --path . -s Tests/sync_break_probe.gd

class HostileApi:
	extends Node
	var save_reply: Dictionary = {"ok": true, "revision": 1, "updated_at": 100, "stored_keys": ["Resources", "Skins", "Cosmetics"]}
	var load_reply: Dictionary = {"ok": true, "data": {"payload": {}, "revision": 0, "updated_at": 0}}
	var save_reply_queue: Array = []
	var save_calls: int = 0
	var load_calls: int = 0
	var save_delay_frames: int = 0
	var last_save_payload: Dictionary = {}

	func has_account() -> bool:
		return true

	func call_api(path: String, payload: Dictionary = {}, _timeout_s: float = 15.0) -> Dictionary:
		if path == "/api/progress/save":
			save_calls += 1
			last_save_payload = payload.duplicate(true)
			for _i in range(save_delay_frames):
				await Engine.get_main_loop().process_frame
			if not save_reply_queue.is_empty():
				return save_reply_queue.pop_front()
			return save_reply
		load_calls += 1
		return load_reply


class HostileCollection:
	extends RefCounted
	var stored: Dictionary = {}
	var fail_read: bool = false
	var read_error: Variant = {}
	var fail_update: bool = false
	var read_calls: int = 0
	var add_calls: int = 0
	var update_calls: int = 0
	var documents: Array[Node] = []

	func write_calls() -> int:
		return add_calls + update_calls

	func _document() -> Variant:
		var fields := {}
		for key in stored:
			fields[key] = Utilities.to_firebase_type(stored[key])
		var doc_script: Script = load("res://addons/godot-firebase/firestore/firestore_document.gd")
		var document = doc_script.new({"fields": fields, "name": "projects/audit/databases/(default)/documents/users/audit_uid"})
		if document is Node:
			documents.append(document)
		return document

	func get_doc_with_error(_document_id: String, _from_cache: bool = false, _is_listener: bool = false) -> Dictionary:
		read_calls += 1
		await Engine.get_main_loop().process_frame
		if fail_read:
			return {"document": null, "error": read_error}
		if stored.is_empty():
			return {"document": null, "error": {"code": 404, "status": "NOT_FOUND"}}
		return {"document": _document(), "error": {}}

	func get_doc(document_id: String, from_cache: bool = false, is_listener: bool = false) -> Variant:
		var response: Dictionary = await get_doc_with_error(document_id, from_cache, is_listener)
		return response.get("document", null)

	func add(_document_id: String, data: Dictionary = {}) -> Variant:
		add_calls += 1
		await Engine.get_main_loop().process_frame
		if not stored.is_empty():
			return null
		stored = data.duplicate(true)
		return {"name": "users/audit_uid"}

	func update(document) -> Variant:
		update_calls += 1
		if document is Node and not documents.has(document):
			documents.append(document)
		await Engine.get_main_loop().process_frame
		if fail_update or str(document.doc_name).is_empty():
			return null
		var plain := {}
		for key in document.keys():
			plain[key] = Utilities.from_firebase_type(document.document[key])
		stored = plain.duplicate(true)
		return {"name": "users/audit_uid"}

	func free_documents() -> void:
		for document in documents:
			if is_instance_valid(document):
				document.free()
		documents.clear()


class HostileFs:
	extends Node
	signal error(error_result)
	var col := HostileCollection.new()

	func collection(_path: String) -> HostileCollection:
		return col


var ok := true
var cases := 0
var asserts := 0


func _init() -> void:
	_run.call_deferred()


func _check(condition: bool, message: String) -> void:
	asserts += 1
	if not condition:
		ok = false
		print("PROBE FAIL: ", message)


func _case(label: String) -> void:
	cases += 1
	print("BREAK_CASE ", label)


func _small(money: int = 123) -> Dictionary:
	return {"Resources": {"money": money, "diamond": 4}}


func _reset(ps, api: HostileApi, fs: HostileFs) -> void:
	fs.col.free_documents()
	fs.col.stored = {}
	fs.col.fail_read = false
	fs.col.read_error = {}
	fs.col.fail_update = false
	fs.col.read_calls = 0
	fs.col.add_calls = 0
	fs.col.update_calls = 0
	api.save_reply = {"ok": true, "revision": 1, "updated_at": 100, "stored_keys": ["Resources", "Skins", "Cosmetics"]}
	api.load_reply = {"ok": true, "data": {"payload": {}, "revision": 0, "updated_at": 0}}
	api.save_reply_queue.clear()
	api.save_calls = 0
	api.load_calls = 0
	api.save_delay_frames = 0
	api.last_save_payload = {}
	ps.fake_api = api
	ps.fake_fs = fs
	ps.fake_uid = "audit_uid"
	ps.manual_meta.clear()
	ps._manual_upload_meta_uid = ""
	ps.local_payload = _small()
	ps.reset_for_account()
	ps.cloud_read_blocked = false
	ps.fs_push_pending = false
	ps._last_pushed_signature = ""
	ps.last_cloud_revision = 0
	ps.last_cloud_ts = 0
	ps.local_updated_at = 0
	ps._dirty = false
	ps._debounce_left = 300.0
	ps._busy = false
	ps._applying = false
	ps._manual_upload_in_flight = false
	ps._startup_sync_active = false
	ps._background_sync_scheduled = false
	ps._push_failed = false
	ps.cloud_push_failures = 0
	ps.set_process(false)


func _wait_idle(ps, max_seconds: float = 5.0) -> void:
	var waited := 0.0
	while bool(ps._busy) and waited < max_seconds:
		await create_timer(0.05).timeout
		waited += 0.05


func _run() -> void:
	await process_frame
	await process_frame
	var fake_script: Script = load("res://Tests/sync_edge_fake.gd")
	if fake_script == null:
		print("PROBE FAIL: cannot load sync fake")
		quit(1)
		return
	var ps = fake_script.new()
	root.add_child(ps)
	var api := HostileApi.new()
	var fs := HostileFs.new()
	root.add_child(api)
	root.add_child(fs)

	# 1. Автоматика при любом враждебном Firebase: сервер сохранён, FS не тронут.
	_case("auto_never_writes_firebase")
	for mode in ["fail_read", "fail_update", "missing_node", "fs_oversized"]:
		_reset(ps, api, fs)
		fs.col.stored = {"uid": "audit_uid", "nickname": "Audit"}
		if mode == "fail_read":
			fs.col.fail_read = true
			fs.col.read_error = {}
			ps._fs_read_verified = false
		elif mode == "fail_update":
			fs.col.fail_update = true
			ps._fs_read_verified = true
			ps._fs_document_exists = true
		elif mode == "missing_node":
			ps.fake_fs = null
		elif mode == "fs_oversized":
			ps.local_payload = {"Resources": {"money": 1}, "Cosmetics": {"equipped_frame": "x".repeat(950000)}}
		ps.mark_dirty()
		await ps.push_progress()
		await _wait_idle(ps)
		_check(api.save_calls == 1, mode + ": AUTO must save to server once")
		_check(fs.col.write_calls() == 0, mode + ": AUTO wrote to Firebase")
		_check(int(ps.fs_pushes_sent) == 0, mode + ": AUTO counted a Firebase write")
		_check(not bool(ps.fs_push_pending), mode + ": AUTO set fs_push_pending")

	# 2. Конфликт ревизий штормом: слияние один раз, без бесконечного цикла.
	_case("auto_conflict_storm")
	_reset(ps, api, fs)
	api.save_reply = {"ok": false, "error": "revision_conflict"}
	api.load_reply = {"ok": true, "data": {"payload": _small(200), "revision": 5, "updated_at": 500}}
	var r2: Dictionary = await ps._push_progress_result(false, int(ps.session_generation), -1, "", false)
	_check(api.save_calls == 1, "conflict storm: expected 1 save (merge converged), got %d" % api.save_calls)
	_check(int(ps.local_payload.get("Resources", {}).get("money", 0)) == 200, "conflict storm: merged snapshot not applied")
	_check(fs.col.write_calls() == 0, "conflict storm: AUTO touched Firebase")
	_check(str(r2.get("error", "")) != "", "conflict storm: empty result")

	# 2b. Конфликт + resolve не может прочитать состояние: ровно 2 попытки, стоп.
	_case("auto_conflict_exhausted")
	_reset(ps, api, fs)
	api.save_reply = {"ok": false, "error": "revision_conflict"}
	api.load_reply = {"ok": false, "error": "network_error_test"}
	var r2b: Dictionary = await ps._push_progress_result(false, int(ps.session_generation), -1, "", false)
	_check(str(r2b.get("error", "")) == "revision_conflict", "conflict exhausted: wrong terminal error %s" % str(r2b.get("error", "")))
	_check(api.save_calls == 2, "conflict exhausted: expected bounded 2 saves, got %d" % api.save_calls)
	_check(bool(ps._dirty), "conflict exhausted: dirty must stay for later retry")
	_check(fs.col.write_calls() == 0, "conflict exhausted: AUTO touched Firebase")

	# 3. Враждебные, но легальные ответы сервера (Dictionary с мусором внутри).
	_case("hostile_server_replies")
	_reset(ps, api, fs)
	api.save_reply = {"ok": true, "revision": 9, "updated_at": 900}
	var r3a: Dictionary = await ps._push_progress_result(false, int(ps.session_generation), -1, "", false)
	_check(str(r3a.get("error", "")) == "server_incomplete", "no stored_keys: expected server_incomplete, got %s" % str(r3a.get("error", "")))
	_check(bool(ps._dirty), "no stored_keys: dirty must stay")
	_reset(ps, api, fs)
	api.save_reply = {"ok": true, "revision": "seven", "updated_at": "soon", "stored_keys": ["Resources", "Skins", "Cosmetics"]}
	var r3b: Dictionary = await ps._push_progress_result(false, int(ps.session_generation), -1, "", false)
	_check(bool(r3b.get("ok", false)), "string revision: AUTO should still succeed, got %s" % str(r3b))
	_check(int(ps.last_cloud_revision) == 0, "string revision must not poison last_cloud_revision")
	_reset(ps, api, fs)
	api.save_reply = {"ok": true, "revision": -5, "updated_at": -99, "stored_keys": [123, null, {}]}
	var r3c: Dictionary = await ps._push_progress_result(false, int(ps.session_generation), -1, "", false)
	_check(str(r3c.get("error", "")) == "server_incomplete", "garbage stored_keys: expected server_incomplete, got %s" % str(r3c.get("error", "")))

	# 4. Офлайн -> онлайн: снимок уходит по сигналу сети; флап в полёте безвреден.
	_case("offline_then_online")
	_reset(ps, api, fs)
	api.save_reply = {"ok": false, "error": "network_error_test", "http_code": 0}
	ps.mark_dirty()
	await ps.push_progress()
	_check(api.save_calls == 1 and bool(ps._dirty), "offline: push must fail and stay dirty")
	api.save_reply = {"ok": true, "revision": 2, "updated_at": 200, "stored_keys": ["Resources", "Skins", "Cosmetics"]}
	api.save_delay_frames = 2
	ps._on_network_status_changed(false)
	ps._on_network_status_changed(true)
	await _wait_idle(ps)
	ps._on_network_status_changed(true)
	await _wait_idle(ps)
	_check(api.save_calls == 2, "online flap: expected exactly 1 retry save, got %d" % api.save_calls)
	_check(not bool(ps._dirty), "online flap: dirty must clear after success")
	_check(fs.col.write_calls() == 0, "online flap: AUTO touched Firebase")

	# 5. Шторм mark_dirty + flush_now при живом _process: coalescing, без дублей.
	_case("mark_dirty_storm")
	_reset(ps, api, fs)
	api.save_delay_frames = 2
	ps.set_process(true)
	for i in range(50):
		ps.mark_dirty()
		if i % 10 == 0:
			ps.flush_now()
		if i % 10 == 9:
			await process_frame
	await create_timer(1.5).timeout
	await _wait_idle(ps)
	ps.set_process(false)
	_check(api.save_calls >= 1 and api.save_calls <= 3, "storm: saves must coalesce (1..3), got %d" % api.save_calls)
	_check(not bool(ps._dirty), "storm: dirty must settle false")
	_check(fs.col.write_calls() == 0, "storm: AUTO touched Firebase")

	# 6. Мутация прогресса в полёте: второй push несёт свежий снимок, не старый.
	_case("midflight_mutation")
	_reset(ps, api, fs)
	api.save_delay_frames = 3
	ps.local_payload = _small(100)
	ps.mark_dirty()
	ps.push_progress()
	await process_frame
	ps.local_payload = _small(777)
	await _wait_idle(ps)
	_check(api.save_calls == 1, "midflight: first save expected")
	await ps._push_progress_result(false, int(ps.session_generation), -1, "", false)
	_check(api.save_calls == 2, "midflight: changed snapshot must re-push, saves=%d" % api.save_calls)
	_check(str(api.last_save_payload.get("payload", "")).contains("\"money\":777"), "midflight: second save must carry fresh money=777")

	# 7. Смена аккаунта в полёте: завершение старого запроса ничего не применяет.
	_case("account_switch_midflight")
	_reset(ps, api, fs)
	api.save_delay_frames = 3
	ps.local_payload = _small(100)
	ps.mark_dirty()
	ps.push_progress()
	await process_frame
	ps.cancel()
	ps.fake_uid = "other_uid"
	ps.local_payload = _small(555)
	await create_timer(0.6).timeout
	await _wait_idle(ps)
	_check(int(ps.local_payload.get("Resources", {}).get("money", 0)) == 555, "switch midflight: new account data overwritten by stale completion")
	_check(str(api.last_save_payload.get("payload", "")).contains("\"money\":100"), "switch midflight: in-flight save must carry frozen old snapshot")
	_check(fs.col.write_calls() == 0, "switch midflight: AUTO touched Firebase")

	# 8. Реентерабельность: второй одновременный push получает busy.
	_case("reentrant_push")
	_reset(ps, api, fs)
	api.save_delay_frames = 3
	ps.mark_dirty()
	ps.push_progress()
	await process_frame
	var r8: Dictionary = await ps._push_progress_result(false, int(ps.session_generation), -1, "", false)
	_check(str(r8.get("error", "")) == "busy", "reentrant: second push must be busy, got %s" % str(r8.get("error", "")))
	await _wait_idle(ps)
	_check(api.save_calls == 1, "reentrant: exactly one save expected, got %d" % api.save_calls)

	# 9. Устаревшее поколение: account_changed без сетевого вызова.
	_case("stale_generation")
	_reset(ps, api, fs)
	var r9: Dictionary = await ps._push_progress_result(false, int(ps.session_generation) - 1, -1, "", false)
	_check(str(r9.get("error", "")) == "account_changed", "stale gen: expected account_changed, got %s" % str(r9.get("error", "")))
	_check(api.save_calls == 0, "stale gen: no save allowed")

	# 10. Пустой и гигантский снимки: отказ без сети и без Firebase.
	_case("empty_and_oversized")
	_reset(ps, api, fs)
	ps.local_payload = {}
	ps.mark_dirty()
	var r10: Dictionary = await ps._push_progress_result(false, int(ps.session_generation), -1, "", false)
	_check(str(r10.get("error", "")) == "empty_snapshot", "empty payload: expected empty_snapshot, got %s" % str(r10.get("error", "")))
	_check(api.save_calls == 0, "empty payload: no save allowed")
	_reset(ps, api, fs)
	ps.local_payload = {"Resources": {"money": 1}, "Cosmetics": {"equipped_frame": "x".repeat(5100000)}}
	ps.mark_dirty()
	var r10b: Dictionary = await ps._push_progress_result(false, int(ps.session_generation), -1, "", false)
	_check(str(r10b.get("error", "")) == "payload_too_large", "oversized: expected payload_too_large, got %s" % str(r10b.get("error", "")))
	_check(api.save_calls == 0, "oversized: no save allowed")
	_check(bool(ps._dirty), "oversized: dirty must stay")
	ps.local_payload = _small(321)
	await ps._push_progress_result(false, int(ps.session_generation), -1, "", false)
	_check(api.save_calls == 1, "oversized recovery: small payload must save")

	# 11. Флаги-гейты: startup/manual/background блокируют flush и _process.
	_case("gate_flags")
	_reset(ps, api, fs)
	ps.mark_dirty()
	ps._startup_sync_active = true
	ps.flush_now()
	_check(api.save_calls == 0, "gate startup: flush must be a no-op")
	ps._startup_sync_active = false
	ps._manual_upload_in_flight = true
	ps.flush_now()
	_check(api.save_calls == 0, "gate manual: flush must be a no-op")
	ps._manual_upload_in_flight = false
	ps._background_sync_scheduled = true
	ps.set_process(true)
	await create_timer(0.4).timeout
	ps.set_process(false)
	_check(api.save_calls == 0, "gate background: _process must not push")
	ps._background_sync_scheduled = false
	ps.flush_now()
	await _wait_idle(ps)
	_check(api.save_calls == 1, "gate cleared: flush must push")

	# 12. _applying: mark_dirty во время применения облачного снимка игнорируется.
	_case("applying_guard")
	_reset(ps, api, fs)
	ps._applying = true
	ps.mark_dirty()
	_check(not bool(ps._dirty), "applying: mark_dirty must be ignored")
	ps._applying = false
	ps.mark_dirty()
	_check(bool(ps._dirty), "applying cleared: mark_dirty must work")

	# 13. cloud_read_blocked больше не останавливает автоматику (CAS сервера — замок).
	_case("blocked_auto_attempts")
	_reset(ps, api, fs)
	ps.cloud_read_blocked = true
	ps.local_payload = _small(100)
	ps.mark_dirty()
	var r13: Dictionary = await ps._push_progress_result(false, int(ps.session_generation), -1, "", false)
	_check(bool(r13.get("ok", false)), "blocked: AUTO must attempt and succeed, got %s" % str(r13))
	_check(api.save_calls == 1, "blocked: one save expected")
	_check(bool(ps.cloud_read_blocked), "blocked: AUTO must not clear the flag itself")
	_check(fs.col.write_calls() == 0, "blocked: AUTO touched Firebase")
	_reset(ps, api, fs)
	ps.cloud_read_blocked = true
	api.save_reply_queue = [{"ok": false, "error": "revision_conflict"}]
	api.load_reply = {"ok": true, "data": {"payload": _small(200), "revision": 5, "updated_at": 500}}
	ps.local_payload = _small(100)
	ps.mark_dirty()
	var r13b: Dictionary = await ps._push_progress_result(false, int(ps.session_generation), -1, "", false)
	# Слияние сошлось ровно с облачным снимком: повторный save не нужен (как в кейсе 2).
	_check(api.save_calls == 1, "blocked+conflict: merge converged, no second save expected, saves=%d" % api.save_calls)
	_check(int(ps.local_payload.get("Resources", {}).get("money", 0)) == 200, "blocked+conflict: merged snapshot lost")
	_check(not bool(ps.cloud_read_blocked), "blocked+conflict: successful resolve must clear blocked")

	# 14. Ручная кнопка при падающем Firebase: partial без кулдауна, ретрай лечит.
	_case("manual_firebase_partial")
	_reset(ps, api, fs)
	fs.col.stored = {"uid": "audit_uid", "nickname": "Audit"}
	fs.col.fail_update = true
	api.load_reply = {"ok": true, "data": {"payload": {}, "revision": 0, "updated_at": 0}}
	var m14: Dictionary = await ps.upload_progress_manually()
	_check(str(m14.get("error", "")) == "firebase_pending", "manual partial: expected firebase_pending, got %s" % str(m14.get("error", "")))
	_check(int(ps.manual_upload_cooldown_remaining()) == 0, "manual partial: cooldown must not start")
	fs.col.fail_update = false
	var m14b: Dictionary = await ps.upload_progress_manually()
	_check(bool(m14b.get("ok", false)), "manual partial retry: must succeed after heal, got %s" % str(m14b.get("error", "")))
	_check(int(ps.manual_upload_cooldown_remaining()) > 0, "manual partial retry: cooldown must start after full success")

	# 15. Ручная кнопка при конфликте: без слияния, без Firebase, без кулдауна.
	_case("manual_conflict")
	_reset(ps, api, fs)
	fs.col.stored = {"uid": "audit_uid", "nickname": "Audit"}
	api.save_reply = {"ok": false, "error": "revision_conflict"}
	api.load_reply = {"ok": true, "data": {"payload": _small(200), "revision": 9, "updated_at": 900}}
	var m15: Dictionary = await ps.upload_progress_manually()
	_check(str(m15.get("error", "")) == "revision_conflict", "manual conflict: wrong error %s" % str(m15.get("error", "")))
	_check(int(ps.local_payload.get("Resources", {}).get("money", 0)) == 123, "manual conflict: local progress changed")
	_check(not fs.col.stored.has("progress"), "manual conflict: Firebase overwritten before server acceptance")
	_check(api.load_calls == 1, "manual conflict: must do preflight load only, loads=%d" % api.load_calls)
	_check(int(ps.manual_upload_cooldown_remaining()) == 0, "manual conflict: cooldown must not start")

	# 16. Полная запись при входе: FS-guard pending и доталкивание без повторного save.
	_case("full_pending_catchup")
	_reset(ps, api, fs)
	fs.col.stored = {"uid": "audit_uid", "nickname": "Audit"}
	fs.col.fail_read = true
	fs.col.read_error = {}
	ps._fs_read_verified = false
	var sent16_before: int = int(ps.fs_pushes_sent)
	await ps.push_progress_full()
	_check(api.save_calls == 1, "full: server save expected once")
	_check(bool(ps.fs_push_pending), "full: unread FS must stay pending")
	_check(int(ps.fs_pushes_sent) == sent16_before, "full: failed FS write must not count as sent")
	fs.col.fail_read = false
	await ps.push_progress_full()
	_check(int(ps.fs_pushes_sent) == sent16_before + 1, "full catch-up: FS write must recover")
	_check(api.save_calls == 1, "full catch-up: server save must not repeat")
	_check(not bool(ps.fs_push_pending), "full catch-up: pending must clear")

	# 17. Битый документ Firestore: чтение не падает, полная запись после лечит.
	_case("garbage_fs_document")
	_reset(ps, api, fs)
	fs.col.stored = {"uid": "audit_uid", "progress": 999, "progress_updated_at": "oops", "nickname": "Audit"}
	var st17: Dictionary = await ps._fs_load_state("audit_uid")
	_check(st17 is Dictionary, "garbage FS doc: _fs_load_state must return a Dictionary")
	var sent17_before: int = int(ps.fs_pushes_sent)
	await ps.push_progress_full()
	_check(int(ps.fs_pushes_sent) == sent17_before + 1, "garbage FS doc: FULL write must recover")
	var prog17: Variant = JSON.parse_string(str(fs.col.stored.get("progress", "")))
	_check(prog17 is Dictionary and (prog17 as Dictionary).has("Resources"), "garbage FS doc: stored progress must be a valid snapshot")

	# 18. Закрытие окна с грязным снимком: хотя бы попытка отправки, без падений.
	_case("wm_close_push")
	_reset(ps, api, fs)
	ps.mark_dirty()
	ps._debounce_left = 300.0
	ps._notification(Node.NOTIFICATION_WM_CLOSE_REQUEST)
	await _wait_idle(ps)
	await create_timer(0.3).timeout
	_check(api.save_calls >= 1, "wm close: dirty snapshot must be attempted")

	fs.col.free_documents()
	ps.queue_free()
	fs.queue_free()
	api.queue_free()
	await process_frame
	print("SYNC_BREAK cases=", cases, " asserts=", asserts, " ok=", ok)
	if not ok:
		quit(1)
		return
	print("SYNC_BREAK OK cases=%d asserts=%d auto_no_firebase=1 conflict_bounded=1 switch_midflight=1 offline_online=1 manual_partial=1 blocked_attempt=1" % [cases, asserts])
	quit(0)
