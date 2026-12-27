extends SceneTree
## Adversarial sync/manual-upload regression probe.
##
## This is intentionally not a happy-path suite. Every API/Firestore await can
## be delayed, and the production ProgressSync implementation is not patched by
## this file. A failing check is a real candidate regression and makes the probe
## exit non-zero. Run from the project root:
##   godot --headless --path . -s Tests/sync_adversarial_probe.gd

class AdvApi:
	extends Node
	var load_reply: Dictionary = {"ok": true, "data": {"payload": "", "revision": 0, "updated_at": 0}}
	var save_reply: Dictionary = {
		"ok": true, "revision": 1, "updated_at": 100,
		"stored_keys": ["Resources", "Skins", "Cosmetics", "Turrets", "Spells", "LevelOption", "Promotion", "Mastery", "PathOfGlory"],
	}
	var load_replies: Array = []
	var save_replies: Array = []
	var load_delays: Array = []
	var save_delays: Array = []
	var load_calls: Array = []
	var save_calls: Array = []
	var account_available: bool = true

	func has_account() -> bool:
		return account_available

	func _delay(queue: Array) -> float:
		if queue.is_empty():
			return 0.0
		return float(queue.pop_front())

	func _reply(default_reply: Dictionary, queue: Array) -> Dictionary:
		if queue.is_empty():
			return default_reply
		var value: Variant = queue.pop_front()
		return value if value is Dictionary else default_reply

	func call_api(path: String, payload: Dictionary = {}, _timeout_s: float = 15.0, _max_retries: int = 3) -> Dictionary:
		if path == "/api/progress/load":
			load_calls.append({"path": path, "payload": payload.duplicate(true)})
			var load_delay := _delay(load_delays)
			if load_delay > 0.0:
				await get_tree().create_timer(load_delay).timeout
			return _reply(load_reply, load_replies)
		if path == "/api/progress/save":
			save_calls.append({"path": path, "payload": payload.duplicate(true)})
			var save_delay := _delay(save_delays)
			if save_delay > 0.0:
				await get_tree().create_timer(save_delay).timeout
			return _reply(save_reply, save_replies)
		return {"ok": false, "error": "unexpected_test_path"}


class AdvCollection:
	extends RefCounted
	var stores: Dictionary = {}
	var read_delays: Array = []
	var update_delays: Array = []
	var add_delays: Array = []
	var read_calls: Array = []
	var update_calls: Array = []
	var add_calls: Array = []
	var fail_read_uids: Dictionary = {}
	var read_errors: Dictionary = {}
	var fail_update: bool = false
	var fail_update_uids: Dictionary = {}
	var update_reply: Variant = null
	var update_reply_set: bool = false
	var add_reply: Variant = null
	var add_reply_set: bool = false
	# FirestoreDocument extends Node; retain and free fake documents explicitly.
	var documents: Array[Node] = []

	func _delay(queue: Array) -> float:
		if queue.is_empty():
			return 0.0
		return float(queue.pop_front())

	func _fields(uid: String) -> Dictionary:
		var value: Variant = stores.get(uid, {})
		return (value as Dictionary).duplicate(true) if value is Dictionary else {}

	func _document(uid: String) -> Variant:
		var fields := {}
		for key in _fields(uid):
			fields[key] = Utilities.to_firebase_type(_fields(uid)[key])
		var doc_script: Script = load("res://addons/godot-firebase/firestore/firestore_document.gd")
		var document = doc_script.new({"fields": fields, "name": "users/" + uid})
		if document is Node:
			documents.append(document)
		return document

	func get_doc_with_error(document_id: String, _from_cache: bool = false, _is_listener: bool = false) -> Dictionary:
		read_calls.append({"uid": document_id})
		var delay := _delay(read_delays)
		if delay > 0.0:
			await Engine.get_main_loop().create_timer(delay).timeout
		if bool(fail_read_uids.get(document_id, false)):
			return {"document": null, "error": read_errors.get(document_id, {})}
		if not stores.has(document_id) or _fields(document_id).is_empty():
			return {"document": null, "error": {"code": 404, "status": "NOT_FOUND", "message": "missing"}}
		return {"document": _document(document_id), "error": {}}

	func get_doc(document_id: String, from_cache: bool = false, is_listener: bool = false) -> Variant:
		var response: Dictionary = await get_doc_with_error(document_id, from_cache, is_listener)
		return response.get("document", null)

	func update(document) -> Variant:
		var uid := str(document.doc_name)
		if uid.begins_with("users/"):
			uid = uid.substr(7)
		var plain := {}
		for key in document.keys():
			plain[key] = document.get_value(key)
		update_calls.append({"uid": uid, "fields": plain.duplicate(true)})
		if document is Node and not documents.has(document):
			documents.append(document)
		var delay := _delay(update_delays)
		if delay > 0.0:
			await Engine.get_main_loop().create_timer(delay).timeout
		if fail_update or bool(fail_update_uids.get(uid, false)):
			return null
		if update_reply_set:
			return update_reply
		stores[uid] = plain.duplicate(true)
		return {"name": uid}

	func add(document_id: String, data: Dictionary = {}) -> Variant:
		add_calls.append({"uid": document_id, "fields": data.duplicate(true)})
		var delay := _delay(add_delays)
		if delay > 0.0:
			await Engine.get_main_loop().create_timer(delay).timeout
		if not _fields(document_id).is_empty():
			return null
		if add_reply_set:
			return add_reply
		stores[document_id] = data.duplicate(true)
		return {"name": document_id}

	func free_documents() -> void:
		for document in documents:
			if is_instance_valid(document):
				document.free()
		documents.clear()


class AdvFirestore:
	extends Node
	var col: AdvCollection

	func _init() -> void:
		col = AdvCollection.new()

	func collection(_path: String) -> AdvCollection:
		return col


var _checks: int = 0
var _failures: Array[String] = []
var _fixture_seq: int = 0


func _init() -> void:
	_run.call_deferred()


func _check(condition: bool, label: String) -> void:
	_checks += 1
	if not condition:
		_failures.append(label)
		print("ADVERSARIAL FAIL: ", label)


func _payload(money: int = 123) -> Dictionary:
	return {"Resources": {"money": money, "diamond": 4}}


func _new_uid(label: String) -> String:
	_fixture_seq += 1
	return "adv_%s_%d_%d" % [label, Time.get_ticks_usec(), _fixture_seq]


func _fixture(uid: String, local: Dictionary = {}) -> Dictionary:
	var api := AdvApi.new()
	var fs := AdvFirestore.new()
	root.add_child(api)
	root.add_child(fs)
	var sync_script: Script = load("res://Tests/sync_adversarial_fake.gd")
	var ps = sync_script.new()
	ps.fake_api = api
	ps.fake_fs = fs
	ps.fake_uid = uid
	ps.local_payload = local.duplicate(true) if not local.is_empty() else _payload()
	root.add_child(ps)
	ps._startup_firebase_first_enabled = false
	return {"ps": ps, "api": api, "fs": fs, "uid": uid}


func _seed_profile(f: Dictionary, uid: String) -> void:
	(f["fs"] as AdvFirestore).col.stores[uid] = {"uid": uid, "nickname": "Audit"}


func _seed_cloud(f: Dictionary, uid: String, payload: Dictionary, stamp: int = 100) -> void:
	(f["fs"] as AdvFirestore).col.stores[uid] = {
		"uid": uid, "progress": JSON.stringify(payload), "progress_updated_at": stamp,
	}


func _wait_load(api: AdvApi, expected: int) -> bool:
	for _i in range(300):
		if api.load_calls.size() >= expected:
			return true
		await create_timer(0.01).timeout
	return api.load_calls.size() >= expected


func _wait_save(api: AdvApi, expected: int) -> bool:
	for _i in range(300):
		if api.save_calls.size() >= expected:
			return true
		await create_timer(0.01).timeout
	return api.save_calls.size() >= expected


func _wait_manual(ps) -> bool:
	for _i in range(300):
		if bool(ps.manual_done):
			return true
		await create_timer(0.01).timeout
	return bool(ps.manual_done)


func _wait_fs_read(fs: AdvFirestore, expected: int) -> bool:
	for _i in range(300):
		if fs.col.read_calls.size() >= expected:
			return true
		await create_timer(0.01).timeout
	return fs.col.read_calls.size() >= expected


func _wait_update(fs: AdvFirestore, expected: int) -> bool:
	for _i in range(300):
		if fs.col.update_calls.size() + fs.col.add_calls.size() >= expected:
			return true
		await create_timer(0.01).timeout
	return fs.col.update_calls.size() + fs.col.add_calls.size() >= expected


func _wait_fs_done(ps) -> bool:
	for _i in range(300):
		if bool(ps.fs_done):
			return true
		await create_timer(0.01).timeout
	return bool(ps.fs_done)


func _remove_account(uid: String) -> void:
	var storage_script: Script = load("res://Systems/AccountStorage.gd")
	var slug: String = storage_script.sanitize(uid)
	var path := "user://accounts/" + slug
	var dir := DirAccess.open(path)
	if dir != null:
		dir.list_dir_begin()
		var entry := dir.get_next()
		while not entry.is_empty():
			if not dir.current_is_dir():
				dir.remove(entry)
			entry = dir.get_next()
		dir.list_dir_end()
	DirAccess.remove_absolute(ProjectSettings.globalize_path(path))


func _cleanup(f: Dictionary, uids: Array = []) -> void:
	var ps = f.get("ps")
	var api = f.get("api")
	var fs = f.get("fs")
	if is_instance_valid(ps):
		ps.cancel()
		ps.queue_free()
	if is_instance_valid(fs):
		fs.col.free_documents()
		fs.queue_free()
	if is_instance_valid(api):
		api.queue_free()
	await process_frame
	for uid in uids:
		_remove_account(str(uid))


func _test_preflight_cancel() -> void:
	var old_uid := _new_uid("cancel_old")
	var new_uid := _new_uid("cancel_new")
	var f := _fixture(old_uid)
	var ps = f["ps"]
	var api: AdvApi = f["api"]
	var fs: AdvFirestore = f["fs"]
	_seed_profile(f, old_uid)
	_seed_profile(f, new_uid)
	api.load_delays = [0.12]
	ps.start_manual_upload()
	var seen := await _wait_load(api, 1)
	_check(seen, "preflight cancel: load was not started")
	if seen:
		ps.fake_uid = new_uid
		ps.cancel()
	var finished := await _wait_manual(ps)
	_check(finished, "preflight cancel: old coroutine did not finish")
	_check(str(ps.manual_result.get("error", "")) == "account_changed", "preflight cancel: stale result was not account_changed")
	_check(api.save_calls.is_empty(), "preflight cancel: stale preflight reached HTTP save")
	_check(fs.col.update_calls.is_empty() and fs.col.add_calls.is_empty(), "preflight cancel: stale preflight wrote Firestore")
	_check(ps.manual_upload_cooldown_remaining() == 0, "preflight cancel: stale upload started a cooldown")
	# Once the old request has completed, the new account must be usable.
	var second: Dictionary = await ps.upload_progress_manually()
	_check(bool(second.get("ok", false)), "preflight cancel: new account could not upload after old completion")
	await _cleanup(f, [old_uid, new_uid])


func _test_preflight_reset_reentrant() -> void:
	var old_uid := _new_uid("reset_old")
	var new_uid := _new_uid("reset_new")
	var f := _fixture(old_uid)
	var ps = f["ps"]
	var api: AdvApi = f["api"]
	_seed_profile(f, old_uid)
	_seed_profile(f, new_uid)
	api.load_delays = [0.15, 0.0]
	ps.start_manual_upload()
	var seen := await _wait_load(api, 1)
	_check(seen, "preflight reset: load was not started")
	if seen:
		ps.fake_uid = new_uid
		ps.reset_for_account()
	# A reset invalidates the old token. It must not leave the new account behind
	# a permanent busy/in-flight guard while the old request is still pending.
	var second: Dictionary = await ps.upload_progress_manually()
	_check(str(second.get("error", "")) != "busy", "reset_for_account during preflight left the new account busy")
	_check(api.load_calls.size() >= 2, "reset_for_account during preflight did not allow a new-account preflight")
	var finished := await _wait_manual(ps)
	_check(finished, "preflight reset: old coroutine did not finish")
	_check(str(ps.manual_result.get("error", "")) == "account_changed", "preflight reset: stale result was not account_changed")
	await _cleanup(f, [old_uid, new_uid])


func _test_http_save_reset() -> void:
	var old_uid := _new_uid("http_old")
	var new_uid := _new_uid("http_new")
	var f := _fixture(old_uid)
	var ps = f["ps"]
	var api: AdvApi = f["api"]
	var fs: AdvFirestore = f["fs"]
	_seed_profile(f, old_uid)
	_seed_profile(f, new_uid)
	api.save_delays = [0.12]
	ps.start_manual_upload()
	var seen := await _wait_save(api, 1)
	_check(seen, "HTTP save reset: save was not started")
	if seen:
		ps.fake_uid = new_uid
		ps.reset_for_account()
		_check(not bool(ps._busy), "reset_for_account during HTTP save left _busy set")
	var finished := await _wait_manual(ps)
	_check(finished, "HTTP save reset: old coroutine did not finish")
	_check(not bool(ps._busy), "stale HTTP completion left the new account busy")
	_check(fs.col.update_calls.is_empty() and fs.col.add_calls.is_empty(), "stale HTTP completion wrote Firestore after account reset")
	var second: Dictionary = await ps.upload_progress_manually()
	_check(str(second.get("error", "")) != "busy", "new account upload stayed busy after stale HTTP completion")
	await _cleanup(f, [old_uid, new_uid])


func _test_firestore_read_cancel() -> void:
	var old_uid := _new_uid("fsread_old")
	var new_uid := _new_uid("fsread_new")
	var f := _fixture(old_uid)
	var ps = f["ps"]
	var api: AdvApi = f["api"]
	var fs: AdvFirestore = f["fs"]
	_seed_profile(f, old_uid)
	_seed_profile(f, new_uid)
	fs.col.read_delays = [0.12]
	ps.start_manual_upload()
	var seen := await _wait_fs_read(fs, 1)
	_check(seen, "Firestore read cancel: read was not started")
	if seen:
		ps.fake_uid = new_uid
		ps.cancel()
	var finished := await _wait_manual(ps)
	_check(finished, "Firestore read cancel: old coroutine did not finish")
	_check(fs.col.update_calls.is_empty() and fs.col.add_calls.is_empty(), "cancel during Firestore read still wrote a document")
	_check(str(ps.manual_result.get("error", "")) == "account_changed", "Firestore read cancel returned a stale success")
	await _cleanup(f, [old_uid, new_uid])


func _test_firestore_update_cancel() -> void:
	var old_uid := _new_uid("fsupdate_old")
	var new_uid := _new_uid("fsupdate_new")
	var f := _fixture(old_uid)
	var ps = f["ps"]
	var api: AdvApi = f["api"]
	var fs: AdvFirestore = f["fs"]
	_seed_profile(f, old_uid)
	_seed_profile(f, new_uid)
	fs.col.update_delays = [0.12]
	ps.start_manual_upload()
	var seen := await _wait_update(fs, 1)
	_check(seen, "Firestore update cancel: update was not started")
	if seen:
		ps.fake_uid = new_uid
		ps.cancel()
	var finished := await _wait_manual(ps)
	_check(finished, "Firestore update cancel: old coroutine did not finish")
	_check(str(ps.manual_result.get("error", "")) == "account_changed", "Firestore update cancel returned a stale success")
	_check(not fs.col.stores.has(new_uid) or not fs.col.stores[new_uid].has("progress"), "old Firestore completion wrote into the new account")
	_check(ps.manual_upload_cooldown_remaining() == 0, "Firestore update cancel started a new-account cooldown")
	await _cleanup(f, [old_uid, new_uid])


func _test_stale_firestore_read_flags() -> void:
	var old_uid := _new_uid("flags_old")
	var new_uid := _new_uid("flags_new")
	var f := _fixture(old_uid)
	var ps = f["ps"]
	var fs: AdvFirestore = f["fs"]
	# The old document is absent (404), while the new account has a real profile.
	_seed_profile(f, new_uid)
	fs.col.read_delays = [0.12, 0.0]
	ps.start_fs_read(old_uid)
	var seen := await _wait_fs_read(fs, 1)
	_check(seen, "stale Firestore read: old read was not started")
	if seen:
		ps.fake_uid = new_uid
		ps.reset_for_account()
		var new_read: Dictionary = await ps._fs_load_state(new_uid)
		_check(bool(new_read.get("ok", false)) and bool(new_read.get("exists", false)), "stale Firestore read: new-account read failed")
	var old_finished := await _wait_fs_done(ps)
	_check(old_finished, "stale Firestore read: old read did not finish")
	# The old 404 must not overwrite verification state belonging to the new UID.
	_check(bool(ps._fs_read_verified) and bool(ps._fs_document_exists), "stale Firestore read overwrote new-account verification flags")
	await _cleanup(f, [old_uid, new_uid])


func _test_reentrant_press() -> void:
	var uid := _new_uid("reentrant")
	var f := _fixture(uid)
	var ps = f["ps"]
	var api: AdvApi = f["api"]
	var fs: AdvFirestore = f["fs"]
	_seed_profile(f, uid)
	api.load_delays = [0.08]
	api.save_delays = [0.04]
	fs.col.update_delays = [0.04]
	ps.start_manual_upload()
	var seen := await _wait_load(api, 1)
	_check(seen, "reentrant press: first preflight was not started")
	var second: Dictionary = await ps.upload_progress_manually()
	_check(str(second.get("error", "")) == "busy", "reentrant press was not rejected as busy")
	_check(api.load_calls.size() == 1 and api.save_calls.is_empty(), "reentrant press started a duplicate request")
	var finished := await _wait_manual(ps)
	_check(finished and bool(ps.manual_result.get("ok", false)), "reentrant press: first upload did not complete")
	_check(api.save_calls.size() == 1, "reentrant press produced duplicate HTTP saves")
	_check(ps.manual_upload_cooldown_remaining() > 0, "successful upload did not start cooldown")
	var saves_before := api.save_calls.size()
	var third: Dictionary = await ps.upload_progress_manually()
	_check(str(third.get("error", "")) == "cooldown", "post-success press bypassed cooldown")
	_check(api.save_calls.size() == saves_before, "cooldown press reached the server")
	await _cleanup(f, [uid])


func _test_malformed_preflight_missing_data() -> void:
	var uid := _new_uid("bad_missing")
	var f := _fixture(uid)
	var ps = f["ps"]
	var api: AdvApi = f["api"]
	_seed_profile(f, uid)
	api.load_reply = {"ok": true}
	var result: Dictionary = await ps.upload_progress_manually()
	_check(not bool(result.get("ok", true)) and str(result.get("error", "")) == "cloud_state_unverified", "missing preflight data was accepted")
	_check(api.save_calls.is_empty(), "missing preflight data reached HTTP save")
	_check(ps.manual_upload_cooldown_remaining() == 0, "missing preflight data started cooldown")
	await _cleanup(f, [uid])


func _test_malformed_preflight_payload() -> void:
	var uid := _new_uid("bad_payload")
	var f := _fixture(uid)
	var ps = f["ps"]
	var api: AdvApi = f["api"]
	_seed_profile(f, uid)
	api.load_reply = {"ok": true, "data": {"payload": "{not-json", "revision": 0, "updated_at": 0}}
	var result: Dictionary = await ps.upload_progress_manually()
	_check(not bool(result.get("ok", true)) and str(result.get("error", "")) == "cloud_state_unverified", "malformed preflight payload was accepted")
	_check(api.save_calls.is_empty(), "malformed preflight payload reached HTTP save")
	_check(ps.manual_upload_cooldown_remaining() == 0, "malformed preflight payload started cooldown")
	await _cleanup(f, [uid])


func _test_partial_server_keys() -> void:
	var uid := _new_uid("partial_server")
	var local := _payload(123)
	local["Turrets"] = {"Turret_1T1": {"have": true, "level": 2}}
	var f := _fixture(uid, local)
	var ps = f["ps"]
	var api: AdvApi = f["api"]
	var fs: AdvFirestore = f["fs"]
	_seed_profile(f, uid)
	# The server acknowledges only Resources and silently drops Turrets.
	api.save_reply = {"ok": true, "revision": 1, "updated_at": 100, "stored_keys": ["Resources"]}
	var result: Dictionary = await ps.upload_progress_manually()
	_check(not bool(result.get("ok", true)) and str(result.get("error", "")) == "server_incomplete", "partial server write was reported as complete")
	_check(ps.manual_upload_cooldown_remaining() == 0, "partial server write started cooldown")
	_check(fs.col.update_calls.is_empty() and fs.col.add_calls.is_empty(), "partial server write still published Firebase snapshot")
	await _cleanup(f, [uid])


func _test_partial_firebase_retry() -> void:
	var uid := _new_uid("partial_firebase")
	var f := _fixture(uid)
	var ps = f["ps"]
	var api: AdvApi = f["api"]
	var fs: AdvFirestore = f["fs"]
	_seed_profile(f, uid)
	fs.col.fail_update = true
	var first: Dictionary = await ps.upload_progress_manually()
	_check(str(first.get("error", "")) == "firebase_pending" and not bool(first.get("ok", true)), "Firebase partial write was reported as complete")
	_check(ps.manual_upload_cooldown_remaining() == 0, "Firebase partial write started cooldown")
	# A retry is allowed immediately and must eventually finish both channels.
	fs.col.fail_update = false
	api.load_reply = {"ok": true, "data": {"payload": JSON.stringify(_payload()), "revision": 1, "updated_at": 100}}
	api.save_reply = {"ok": true, "revision": 2, "updated_at": 200, "stored_keys": ["Resources", "Skins", "Cosmetics", "Turrets", "Spells", "LevelOption", "Promotion", "Mastery", "PathOfGlory"]}
	var second: Dictionary = await ps.upload_progress_manually()
	_check(bool(second.get("ok", false)), "retry after Firebase partial write was blocked")
	_check(ps.manual_upload_cooldown_remaining() > 0, "successful retry did not start cooldown")
	await _cleanup(f, [uid])


func _test_manual_revision_conflict() -> void:
	var uid := _new_uid("conflict")
	var f := _fixture(uid)
	var ps = f["ps"]
	var api: AdvApi = f["api"]
	var fs: AdvFirestore = f["fs"]
	_seed_profile(f, uid)
	api.load_reply = {"ok": true, "data": {"payload": JSON.stringify(_payload(999)), "revision": 1, "updated_at": 100}}
	api.save_reply = {"ok": false, "error": "revision_conflict", "current_revision": 9}
	var result: Dictionary = await ps.upload_progress_manually()
	_check(str(result.get("error", "")) == "revision_conflict", "manual revision conflict was hidden")
	_check(int(ps.local_payload.get("Resources", {}).get("money", 0)) == 123, "manual conflict pulled/merged cloud progress")
	_check(int(ps.apply_calls) == 0, "manual conflict applied a cloud snapshot")
	_check(fs.col.update_calls.is_empty() and fs.col.add_calls.is_empty(), "manual conflict wrote Firebase")
	_check(api.load_calls.size() == 1, "manual conflict performed an additional pull")
	_check(ps.manual_upload_cooldown_remaining() == 0, "manual conflict started cooldown")
	await _cleanup(f, [uid])


func _test_cooldown_persistence_isolation() -> void:
	var uid_a := _new_uid("persist_a")
	var uid_b := _new_uid("persist_b")
	var f := _fixture(uid_a)
	var ps = f["ps"]
	var api: AdvApi = f["api"]
	_seed_profile(f, uid_a)
	var first: Dictionary = await ps.upload_progress_manually()
	_check(bool(first.get("ok", false)), "cooldown persistence: initial upload failed")
	var until := int(first.get("cooldown_until", 0))
	_check(until > 0, "cooldown persistence: success returned no timestamp")
	var now := int(Time.get_unix_time_from_system())
	_check(until >= now + 12 * 60 * 60 - 5 and until <= now + 12 * 60 * 60 + 5, "cooldown persistence: success did not start a 12-hour cooldown")
	var storage_script: Script = load("res://Systems/AccountStorage.gd")
	var slug_a: String = storage_script.sanitize(uid_a)
	var path: String = storage_script.path_for("manual_upload.json", slug_a)
	_check(FileAccess.file_exists(path), "cooldown persistence: manual_upload.json was not written")
	if FileAccess.file_exists(path):
		var file := FileAccess.open(path, FileAccess.READ)
		var parsed: Variant = JSON.parse_string(file.get_as_text()) if file != null else null
		if file != null:
			file.close()
		_check(parsed is Dictionary and int((parsed as Dictionary).get("cooldown_until", 0)) == until, "cooldown persistence: disk timestamp differs")
	if until > 0:
		_check(ps.manual_upload_cooldown_remaining(until - 100) == 100, "cooldown persistence: 12-hour timestamp math is wrong")
	ps.fake_uid = uid_b
	_check(ps.manual_upload_cooldown_remaining() == 0, "cooldown leaked to another account")
	ps.fake_uid = uid_a
	_check(ps.manual_upload_cooldown_remaining() > 0, "cooldown was not restored after switching back")
	# A fresh ProgressSync instance must reload the same per-account file.
	var f2 := _fixture(uid_a)
	var ps2 = f2["ps"]
	_check(ps2.manual_upload_cooldown_remaining() > 0, "cooldown did not survive a new ProgressSync instance")
	await _cleanup(f2, [])
	await _cleanup(f, [uid_a, uid_b])


func _run() -> void:
	await process_frame
	await process_frame
	await _test_preflight_cancel()
	await _test_preflight_reset_reentrant()
	await _test_http_save_reset()
	await _test_firestore_read_cancel()
	await _test_firestore_update_cancel()
	await _test_stale_firestore_read_flags()
	await _test_reentrant_press()
	await _test_malformed_preflight_missing_data()
	await _test_malformed_preflight_payload()
	await _test_partial_server_keys()
	await _test_partial_firebase_retry()
	await _test_manual_revision_conflict()
	await _test_cooldown_persistence_isolation()
	print("ADVERSARIAL SUMMARY: checks=%d failures=%d" % [_checks, _failures.size()])
	if not _failures.is_empty():
		for failure in _failures:
			print("  - ", failure)
		quit(1)
		return
	print("SYNC_ADVERSARIAL OK")
	quit(0)
