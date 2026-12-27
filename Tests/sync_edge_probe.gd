extends SceneTree

class AuditApi:
	extends Node
	var save_reply: Dictionary = {"ok": true, "revision": 1, "updated_at": 100, "stored_keys": ["Resources", "Skins", "Cosmetics"]}
	var load_reply: Dictionary = {"ok": true, "data": {"payload": {}, "revision": 0, "updated_at": 0}}
	var calls: Array = []
	func has_account() -> bool:
		return true
	func call_api(path: String, payload: Dictionary = {}, _timeout_s: float = 15.0) -> Dictionary:
		calls.append({"path": path, "payload": payload})
		if path == "/api/progress/save":
			return save_reply
		return load_reply

class AuditCollection:
	extends RefCounted
	var owner: Node
	var stored: Dictionary = {}
	var fail_read: bool = false
	var read_error: Variant = {}
	var fail_update: bool = false
	var update_calls: int = 0
	var add_calls: int = 0
	var read_calls: int = 0
	var last_doc_name: String = ""
	# FirestoreDocument extends Node; retain and free fake documents explicitly.
	var documents: Array[Node] = []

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
		last_doc_name = str(document.doc_name)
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

class AuditFirestore:
	extends Node
	signal error(error_result)
	var col: AuditCollection
	func _init() -> void:
		col = AuditCollection.new()
		col.owner = self
	func collection(_path: String) -> AuditCollection:
		return col

var ok := true

func _init() -> void:
	_run.call_deferred()

func _check(condition: bool, message: String) -> void:
	if not condition:
		ok = false
		print("PROBE FAIL: ", message)

func _small_payload(money: int = 123) -> Dictionary:
	return {"Resources": {"money": money, "diamond": 4}}

func _reset_push(ps, api: AuditApi, fs: AuditFirestore) -> void:
	ps.fake_api = api
	ps.fake_fs = fs
	ps.local_payload = _small_payload()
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
	api.calls.clear()

func _save_call_count(api: AuditApi) -> int:
	var count := 0
	for call in api.calls:
		if str(call.get("path", "")) == "/api/progress/save":
			count += 1
	return count

func _wait_for_save(api: AuditApi, expected: int) -> void:
	for _i in range(100):
		if _save_call_count(api) >= expected:
			return
		await create_timer(0.05).timeout

func _wait_for_idle(ps) -> void:
	for _i in range(100):
		if not bool(ps._busy):
			return
		await create_timer(0.05).timeout

func _run() -> void:
	await process_frame
	await process_frame
	var script: Script = load("res://Tests/sync_edge_fake.gd")
	var ps = script.new()
	root.add_child(ps)
	var api := AuditApi.new()
	var fs := AuditFirestore.new()
	root.add_child(fs)
	root.add_child(api)

	# 1. Новая модель: автоматика (push_progress) пишет только на игровой сервер
	# и Firebase не трогает вообще. Полная запись при явном входе
	# (push_progress_full) при неподтверждённом чтении Firebase остаётся
	# pending и доталкивается без повторного server save.
	_reset_push(ps, api, fs)
	fs.col.stored = {"uid": "audit_uid", "nickname": "Audit"}
	fs.col.fail_read = true
	fs.col.read_error = {}
	ps._fs_read_verified = false
	await ps.push_progress()
	_check(api.calls.size() == 1, "AUTO push must reach the game server")
	_check(not ps.fs_push_pending, "AUTO push must not touch Firebase pending")
	_check(ps.fs_pushes_sent == 0, "AUTO push must not write Firebase")
	_check(fs.col.update_calls == 0 and fs.col.add_calls == 0, "AUTO push wrote to Firebase")
	# Полная запись: сервер уже принял снимок, чтение Firebase не подтверждено.
	ps.fs_push_pending = true
	await ps.push_progress_full()
	_check(ps.fs_push_pending, "unread Firebase must remain pending")
	_check(ps.fs_pushes_sent == 0, "unread Firebase must not report a write")
	_check(api.calls.size() == 1, "FULL pending retry must not repeat server save")
	# После восстановления чтения повтор доталкивает только Firebase.
	fs.col.fail_read = false
	await ps.push_progress_full()
	_check(ps.fs_pushes_sent == 1, "pending Firebase write did not recover")
	_check(not ps.fs_push_pending, "pending flag did not clear after recovery")
	_check(api.calls.size() == 1, "Firebase-only retry repeated server save")

	# 2. 404 — подтверждённое отсутствие документа, а не сетевой сбой.
	_reset_push(ps, api, fs)
	fs.col.stored = {}
	fs.col.fail_read = true
	fs.col.read_error = {"code": 404, "status": "NOT_FOUND", "message": "missing"}
	var missing: Dictionary = await ps._fs_load_state("audit_uid")
	_check(bool(missing.get("ok", false)), "404 must be a confirmed missing document")
	_check(not bool(missing.get("exists", true)), "404 must return exists=false")
	_check(ps._fs_read_verified and not ps._fs_document_exists, "404 verification state is wrong")
	fs.col.fail_read = false
	var add_before: int = fs.col.add_calls
	var update_before_missing: int = fs.col.update_calls
	var sent_before_missing: int = ps.fs_pushes_sent
	await ps.push_progress_full()
	_check(fs.col.add_calls == add_before + 1, "missing document must be created with add()")
	_check(fs.col.update_calls == update_before_missing, "missing document must not be updated as existing")
	_check(ps.fs_pushes_sent == sent_before_missing + 1 and not ps.fs_push_pending, "create did not complete")

	# 3. Ошибка update ставит pending; следующий flush повторяет запись.
	_reset_push(ps, api, fs)
	fs.col.stored = {"uid": "audit_uid", "nickname": "Audit"}
	fs.col.fail_read = false
	fs.col.fail_update = true
	ps._fs_read_verified = true
	ps._fs_document_exists = true
	var sent_before_update: int = ps.fs_pushes_sent
	var updates_before_update: int = fs.col.update_calls
	await ps.push_progress_full()
	_check(ps.fs_push_pending, "failed update must remain pending")
	_check(ps.fs_pushes_sent == sent_before_update, "failed update was counted as sent")
	fs.col.fail_update = false
	await ps.push_progress_full()
	_check(not ps.fs_push_pending, "update retry did not clear pending")
	_check(fs.col.update_calls > updates_before_update, "update retry was not attempted")

	# 4. Отсутствующий Firebase-узел также не должен молча очищать pending.
	_reset_push(ps, api, fs)
	ps.fake_fs = null
	await ps.push_progress_full()
	_check(ps.fs_push_pending, "missing Firebase node must remain pending")
	ps.fake_fs = fs
	fs.col.stored = {"uid": "audit_uid", "nickname": "Audit"}
	fs.col.fail_read = false
	fs.col.fail_update = false
	await ps.push_progress_full()
	_check(not ps.fs_push_pending, "Firebase node recovery did not clear pending")

	# 5. Слишком большой снимок не должен молча пропускаться Firebase.
	_reset_push(ps, api, fs)
	fs.col.stored = {"uid": "audit_uid", "nickname": "Audit"}
	fs.col.fail_read = false
	fs.col.fail_update = false
	ps.local_payload = {"Resources": {"money": 1}, "Cosmetics": {"equipped_frame": "x".repeat(900001)}}
	var updates_before: int = fs.col.update_calls
	await ps.push_progress_full()
	_check(ps.fs_push_pending, "oversized Firebase snapshot must remain pending")
	_check(fs.col.update_calls == updates_before, "oversized snapshot was sent to Firebase")
	ps.local_payload = _small_payload(321)
	ps._dirty = true
	await ps.push_progress_full()
	_check(not ps.fs_push_pending, "pending did not clear after snapshot became writable")

	# 6. Оба канала недоступны -> блокировка без изменения локального сейва;
	# после восстановления выполняется повторная сверка и сервер получает снимок.
	_reset_push(ps, api, fs)
	ps.local_payload = _small_payload(100)
	api.load_reply = {"ok": false, "error": "network_error_test"}
	fs.col.stored = {}
	fs.col.fail_read = true
	fs.col.read_error = {}
	await ps.pull_and_merge()
	_check(ps.cloud_read_blocked, "both channels down must block cloud read")
	_check(int(ps.local_payload.get("Resources", {}).get("money", 0)) == 100, "blocked sync changed local save")
	api.load_reply = {"ok": true, "data": {"payload": _small_payload(100), "revision": 1, "updated_at": 100}}
	fs.col.fail_read = false
	fs.col.stored = {"uid": "audit_uid", "progress": JSON.stringify(_small_payload(200)), "progress_updated_at": 200}
	ps._dirty = true
	# Фонового recovery больше нет: разблокировка — повторным явным входом.
	await ps.pull_and_merge()
	await _wait_for_save(api, 1)
	_check(not ps.cloud_read_blocked, "recovery did not clear cloud_read_blocked")
	_check(int(ps.local_payload.get("Resources", {}).get("money", 0)) == 200, "recovery did not choose newer Firebase snapshot")
	_check(_save_call_count(api) == 1, "recovery did not push the snapshot to the server")

	# 7. UI recovery: после повторной сверки показывается выбор источника.
	_reset_push(ps, api, fs)
	ps.ask_enabled = true
	ps.ask_calls = 0
	ps.next_source = "cloud"
	ps.local_payload = _small_payload(100)
	api.load_reply = {"ok": false, "error": "network_error_test"}
	fs.col.stored = {}
	fs.col.fail_read = true
	fs.col.read_error = {}
	await ps.pull_and_merge()
	_check(ps.cloud_read_blocked, "UI both channels down must block")
	api.load_reply = {"ok": true, "data": {"payload": _small_payload(100), "revision": 1, "updated_at": 100}}
	fs.col.fail_read = false
	fs.col.stored = {"uid": "audit_uid", "progress": JSON.stringify(_small_payload(200)), "progress_updated_at": 200}
	ps._dirty = true
	# Разблокировка только явным входом — здесь с диалогом выбора источника.
	await ps.begin_account_sync()
	await _wait_for_save(api, 1)
	_check(ps.ask_calls == 1, "UI recovery did not ask for source")
	_check(not ps.cloud_read_blocked, "UI recovery did not clear blocked state")
	_check(int(ps.local_payload.get("Resources", {}).get("money", 0)) == 200, "UI recovery chose wrong snapshot")
	_check(_save_call_count(api) == 1, "UI recovery did not push to server")

	# 8. Сервер недоступен при чтении: Firebase всё равно получает снимок,
	# а неудачная серверная запись повторяется после восстановления.
	_reset_push(ps, api, fs)
	ps.ask_enabled = false
	ps.local_payload = _small_payload(100)
	api.load_reply = {"ok": false, "error": "network_error_test"}
	api.save_reply = {"ok": false, "error": "network_error_test", "http_code": 0}
	fs.col.stored = {"uid": "audit_uid", "progress": JSON.stringify(_small_payload(200)), "progress_updated_at": 200}
	fs.col.fail_read = false
	fs.col.fail_update = false
	await ps.pull_and_merge()
	await _wait_for_save(api, 1)
	await _wait_for_idle(ps)
	_check(int(ps.local_payload.get("Resources", {}).get("money", 0)) == 200, "server-down sync chose wrong Firebase snapshot")
	_check(ps._push_failed, "server-down save was not marked for retry")
	_check(_save_call_count(api) == 1, "server-down save was not attempted")
	api.save_reply = {"ok": true, "revision": 2, "updated_at": 300, "stored_keys": ["Resources", "Skins", "Cosmetics"]}
	await ps.push_progress()
	await _wait_for_idle(ps)
	_check(not ps._push_failed, "server retry did not clear failure")
	_check(_save_call_count(api) == 2, "server retry was not attempted")

	# 9. Выбор «обновить в облаке»: локальный снимок уходит в Firebase и API.
	_reset_push(ps, api, fs)
	ps.ask_enabled = true
	ps.ask_calls = 0
	ps.next_source = "local"
	ps.local_payload = _small_payload(100)
	api.load_reply = {"ok": true, "data": {"payload": _small_payload(200), "revision": 2, "updated_at": 300}}
	api.save_reply = {"ok": true, "revision": 3, "updated_at": 400, "stored_keys": ["Resources", "Skins", "Cosmetics"]}
	fs.col.stored = {"uid": "audit_uid", "progress": JSON.stringify(_small_payload(200)), "progress_updated_at": 300}
	fs.col.fail_read = false
	fs.col.fail_update = false
	await ps.begin_account_sync()
	await _wait_for_save(api, 1)
	await _wait_for_idle(ps)
	_check(ps.ask_calls == 1, "local choice did not show source dialog")
	_check(int(ps.local_payload.get("Resources", {}).get("money", 0)) == 100, "local choice was not applied")
	_check(_save_call_count(api) == 1, "local choice did not push to server")
	var stored_progress: Variant = JSON.parse_string(str(fs.col.stored.get("progress", "")))
	_check(stored_progress is Dictionary and int((stored_progress as Dictionary).get("Resources", {}).get("money", 0)) == 100, "local choice did not push to Firebase")

	# 10. Manual upload bypasses the ordinary same-signature skip, then starts
	# a persistent per-account 12-hour cooldown only after a complete success.
	_reset_push(ps, api, fs)
	ps.manual_meta.clear()
	ps._manual_upload_meta_uid = ""
	ps.fake_uid = "audit_uid"
	fs.col.stored = {"uid": "audit_uid", "nickname": "Audit"}
	fs.col.fail_read = false
	fs.col.fail_update = false
	api.save_reply = {"ok": true, "revision": 2, "updated_at": 400, "stored_keys": ["Resources", "Skins", "Cosmetics"]}
	api.load_reply = {"ok": true, "data": {"payload": _small_payload(999), "revision": 1, "updated_at": 100}}
	ps._last_pushed_signature = ps.payload_signature(ps.local_payload)
	ps.last_cloud_revision = 1
	var manual_saves_before := _save_call_count(api)
	var first_upload: Dictionary = await ps.upload_progress_manually()
	_check(bool(first_upload.get("ok", false)), "manual upload did not succeed")
	_check(int(ps.local_payload.get("Resources", {}).get("money", 0)) == 123, "revision preflight applied cloud progress")
	_check(_save_call_count(api) == manual_saves_before + 1, "manual upload skipped an already-pushed signature")
	_check(ps.manual_upload_cooldown_remaining() > 0, "successful manual upload did not start cooldown")
	var manual_saves_after_first := _save_call_count(api)
	var limited_upload: Dictionary = await ps.upload_progress_manually()
	_check(str(limited_upload.get("error", "")) == "cooldown", "second manual press was not limited")
	_check(_save_call_count(api) == manual_saves_after_first, "cooldown press reached the server")
	ps._manual_upload_meta_uid = ""
	ps.manual_upload_cooldown_until = 0
	_check(ps.manual_upload_cooldown_remaining() > 0, "cooldown was not reloaded from account metadata")
	ps.fake_uid = "other_uid"
	_check(ps.manual_upload_cooldown_remaining() == 0, "cooldown leaked to another account")
	ps.fake_uid = "audit_uid"

	# 11. If the revision preflight cannot read the server, no save is attempted
	# and the player can retry without waiting for a cooldown.
	_reset_push(ps, api, fs)
	ps.manual_meta.clear()
	ps._manual_upload_meta_uid = ""
	ps.fake_uid = "audit_uid"
	api.load_reply = {"ok": false, "error": "network_error_test", "http_code": 0}
	api.save_reply = {"ok": true, "revision": 2, "updated_at": 400, "stored_keys": ["Resources", "Skins", "Cosmetics"]}
	var preflight_failure: Dictionary = await ps.upload_progress_manually()
	_check(str(preflight_failure.get("error", "")) == "network_error_test", "preflight failure was hidden")
	_check(_save_call_count(api) == 0, "preflight failure still reached progress/save")
	_check(ps.manual_upload_cooldown_remaining() == 0, "preflight failure started cooldown")

	# 12. A failed upload does not start the cooldown and can be retried at once.
	_reset_push(ps, api, fs)
	ps.manual_meta.clear()
	ps._manual_upload_meta_uid = ""
	ps.fake_uid = "audit_uid"
	fs.col.stored = {"uid": "audit_uid", "nickname": "Audit"}
	fs.col.fail_read = false
	fs.col.fail_update = false
	api.load_reply = {"ok": true, "data": {"payload": {}, "revision": 0, "updated_at": 0}}
	api.save_reply = {"ok": false, "error": "network_error_test", "http_code": 0}
	var failed_upload: Dictionary = await ps.upload_progress_manually()
	_check(not bool(failed_upload.get("ok", true)), "failed manual upload reported success")
	_check(ps.manual_upload_cooldown_remaining() == 0, "failed manual upload started cooldown")
	api.save_reply = {"ok": true, "revision": 3, "updated_at": 500, "stored_keys": ["Resources", "Skins", "Cosmetics"]}
	var retry_upload: Dictionary = await ps.upload_progress_manually()
	_check(bool(retry_upload.get("ok", false)), "retry after failed upload was blocked")

	# 12. Server acceptance with an unfinished Firebase write is partial, not a
	# reason to start the cooldown or claim a complete upload.
	_reset_push(ps, api, fs)
	ps.manual_meta.clear()
	ps._manual_upload_meta_uid = ""
	ps.fake_uid = "audit_uid"
	fs.col.stored = {"uid": "audit_uid", "nickname": "Audit"}
	fs.col.fail_read = false
	fs.col.fail_update = true
	api.load_reply = {"ok": true, "data": {"payload": {}, "revision": 0, "updated_at": 0}}
	api.save_reply = {"ok": true, "revision": 4, "updated_at": 600, "stored_keys": ["Resources", "Skins", "Cosmetics"]}
	var partial_upload: Dictionary = await ps.upload_progress_manually()
	_check(str(partial_upload.get("error", "")) == "firebase_pending", "partial upload was reported as complete")
	_check(ps.manual_upload_cooldown_remaining() == 0, "partial upload started cooldown")
	fs.col.fail_update = false
	var partial_retry: Dictionary = await ps.upload_progress_manually()
	_check(bool(partial_retry.get("ok", false)), "partial upload could not be retried")

	# 13. Revision conflict never turns the one-way button into pull/merge.
	_reset_push(ps, api, fs)
	ps.manual_meta.clear()
	ps._manual_upload_meta_uid = ""
	ps.fake_uid = "audit_uid"
	fs.col.stored = {"uid": "audit_uid", "nickname": "Audit"}
	fs.col.fail_read = false
	fs.col.fail_update = false
	api.save_reply = {"ok": false, "error": "revision_conflict"}
	api.load_reply = {"ok": true, "data": {"payload": _small_payload(200), "revision": 9, "updated_at": 900}}
	var conflict_upload: Dictionary = await ps.upload_progress_manually()
	_check(str(conflict_upload.get("error", "")) == "revision_conflict", "revision conflict was hidden")
	_check(int(ps.local_payload.get("Resources", {}).get("money", 0)) == 123, "manual conflict changed local progress")
	_check(not fs.col.stored.has("progress"), "manual conflict overwrote Firebase before server acceptance")
	var conflict_loads := 0
	for call in api.calls:
		if str(call.get("path", "")) == "/api/progress/load":
			conflict_loads += 1
	_check(conflict_loads == 1, "manual conflict did more than the revision preflight")
	_check(ps.manual_upload_cooldown_remaining() == 0, "revision conflict started cooldown")

	# 14. Dialog UI must not expose inventory cosmetics/skins, even if an old
	# summary dictionary still contains those fields from a saved caller.
	var dialog_script: Script = load("res://Systems/ProgressSourceDialog.gd")
	var dialog = dialog_script.new()
	var inventory_summary := {
		"levels": 15, "stars": 40, "towers": 20, "spells": 25, "glory": 12,
		"has_resources": true, "money": 319688, "diamonds": 104,
		"tokens": 370, "critical_damage": 571,
		"has_skins": true, "skin_count": 1,
		"selected_skins": "Turret_2T1:promo_star_bunny",
		"has_cosmetics": true, "cosmetic_count": 9,
		"equipped_cosmetics": "frame_star_bronze/title_guardian/banner_star_jade",
	}
	var dialog_text: String = dialog._summary_text(inventory_summary)
	_check(not dialog_text.contains("promo_star_bunny"), "dialog exposed selected skin")
	_check(not dialog_text.contains("frame_star_bronze"), "dialog exposed equipped cosmetic")
	_check(not dialog_text.contains("title_guardian"), "dialog exposed cosmetic title")
	_check(not dialog_text.contains("banner_star_jade"), "dialog exposed cosmetic banner")
	dialog.free()

	fs.col.free_documents()
	ps.queue_free()
	fs.queue_free()
	api.queue_free()
	await process_frame
	if not ok:
		quit(1)
		return
	print("SYNC_EDGE OK unread_retry=1 missing_404=1 update_retry=1 node_recovery=1 oversized_pending=1 both_down_recovery=1 ui_recovery_dialog=1 server_down_retry=1 local_choice_push=1 manual_upload=1 manual_cooldown=1 manual_preflight=1 manual_retry=1 manual_partial=1 manual_conflict=1 dialog_hides_inventory=1")
	quit(0)
