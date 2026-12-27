extends SceneTree
## Offline regression probe for the Firebase-first login strategy.
## All API and Firestore boundaries are in-memory fakes; no account or cloud
## data is used. Run with: godot --headless --path . -s Tests/startup_firebase_first_probe.gd

class StartupApi:
	extends Node
	var load_replies: Array = []
	var load_delays: Array = []
	var load_calls: Array = []
	var save_calls: Array = []
	var default_load_reply: Dictionary = {"ok": false, "error": "network_error_test"}
	var save_reply: Dictionary = {
		"ok": true, "revision": 2, "updated_at": 300,
		"stored_keys": ["Resources", "Skins", "Cosmetics"],
	}

	func has_account() -> bool:
		return true

	func call_api(path: String, payload: Dictionary = {}, timeout_s: float = 15.0, max_retries: int = 3) -> Dictionary:
		var record := {
			"path": path, "payload": payload.duplicate(true),
			"timeout": timeout_s, "max_retries": max_retries,
		}
		if path == "/api/progress/load":
			load_calls.append(record)
			var delay := 0.0
			if not load_delays.is_empty():
				var delay_value: Variant = load_delays.pop_front()
				delay = float(delay_value)
			if delay > 0.0:
				await get_tree().create_timer(delay).timeout
			var reply: Dictionary = default_load_reply
			if not load_replies.is_empty():
				var queued: Variant = load_replies.pop_front()
				if queued is Dictionary:
					reply = queued
			return reply
		if path == "/api/progress/save":
			save_calls.append(record)
			return save_reply
		return {"ok": false, "error": "unexpected_test_path"}


class StartupCollection:
	extends RefCounted
	var stored: Dictionary = {}
	var read_calls: int = 0
	var update_calls: int = 0
	var add_calls: int = 0
	var fail_read: bool = false
	var fail_update: bool = false
	# FirestoreDocument is a Node. Keep track of documents created by the fake
	# so the probe can free them instead of leaking resources at engine exit.
	var documents: Array[Node] = []

	func _document() -> Variant:
		var fields := {}
		for key in stored:
			fields[key] = Utilities.to_firebase_type(stored[key])
		var doc_script: Script = load("res://addons/godot-firebase/firestore/firestore_document.gd")
		var document = doc_script.new({"fields": fields, "name": "users/audit_uid"})
		if document is Node:
			documents.append(document)
		return document

	func get_doc_with_error(_document_id: String, _from_cache: bool = false, _is_listener: bool = false) -> Dictionary:
		read_calls += 1
		await Engine.get_main_loop().process_frame
		if fail_read:
			return {"document": null, "error": {}}
		if stored.is_empty():
			return {"document": null, "error": {"code": 404, "status": "NOT_FOUND"}}
		return {"document": _document(), "error": {}}

	func get_doc(document_id: String, from_cache: bool = false, is_listener: bool = false) -> Variant:
		var response: Dictionary = await get_doc_with_error(document_id, from_cache, is_listener)
		return response.get("document", null)

	func update(document) -> Variant:
		update_calls += 1
		if document is Node and not documents.has(document):
			documents.append(document)
		await Engine.get_main_loop().process_frame
		if fail_update:
			return null
		var plain := {}
		for key in document.keys():
			plain[key] = Utilities.from_firebase_type(document.document[key])
		stored = plain.duplicate(true)
		return {"name": "users/audit_uid"}

	func add(_document_id: String, data: Dictionary = {}) -> Variant:
		add_calls += 1
		await Engine.get_main_loop().process_frame
		if not stored.is_empty():
			return null
		stored = data.duplicate(true)
		return {"name": "users/audit_uid"}

	func free_documents() -> void:
		for document in documents:
			if is_instance_valid(document):
				document.free()
		documents.clear()


class StartupFirestore:
	extends Node
	var col: StartupCollection

	func _init() -> void:
		col = StartupCollection.new()

	func collection(_path: String) -> StartupCollection:
		return col


var ok := true


func _init() -> void:
	_run.call_deferred()


func _check(condition: bool, message: String) -> void:
	if not condition:
		ok = false
		print("PROBE FAIL: ", message)


func _payload(money: int) -> Dictionary:
	return {"Resources": {"money": money, "diamond": maxi(1, money / 10)}}


func _server(payload: Dictionary, stamp: int, revision: int = 1) -> Dictionary:
	return {"ok": true, "data": {"payload": payload, "revision": revision, "updated_at": stamp}}


func _reset(ps, api: StartupApi, fs: StartupFirestore, local: Dictionary, cloud: Dictionary, cloud_ts: int) -> void:
	# Invalidate any previous coroutine before reusing the in-memory double.
	ps.session_generation += 1
	ps._startup_sync_token += 1
	ps._startup_sync_active = false
	ps._busy = false
	ps._applying = false
	ps._background_sync_scheduled = false
	ps._background_sync_generation = -1
	ps._firebase_first_context_valid = false
	ps._startup_firebase_first_enabled = true
	ps.fake_api = api
	ps.fake_fs = fs
	ps.fake_uid = "audit_uid"
	ps.local_payload = local.duplicate(true)
	ps.ask_enabled = true
	ps.next_source = "cloud"
	ps.ask_calls = 0
	ps.cloud_read_blocked = false
	ps.fs_push_pending = false
	ps._last_pushed_signature = ""
	ps.last_cloud_revision = 0
	ps.last_cloud_ts = 0
	ps.local_updated_at = 0
	ps._dirty = false
	ps._debounce_left = 300.0
	ps.reset_for_account()
	api.load_replies.clear()
	api.load_delays.clear()
	api.load_calls.clear()
	api.save_calls.clear()
	api.default_load_reply = {"ok": false, "error": "network_error_test"}
	fs.col.stored = {}
	fs.col.read_calls = 0
	fs.col.update_calls = 0
	fs.col.add_calls = 0
	fs.col.fail_read = false
	fs.col.fail_update = false
	if not cloud.is_empty():
		fs.col.stored = {
			"uid": "audit_uid", "progress": JSON.stringify(cloud),
			"progress_updated_at": cloud_ts,
		}


func _wait_for_load(api: StartupApi, expected: int) -> bool:
	for _i in range(200):
		if api.load_calls.size() >= expected:
			return true
		await create_timer(0.01).timeout
	return false


func _wait_idle(ps) -> bool:
	for _i in range(300):
		if not bool(ps._busy) and not bool(ps._startup_sync_active) and not bool(ps._background_sync_scheduled):
			return true
		await create_timer(0.01).timeout
	return false


func _run() -> void:
	await process_frame
	await process_frame
	var sync_script: Script = load("res://Tests/sync_edge_fake.gd")
	if sync_script == null:
		print("PROBE FAIL: cannot load startup sync fake")
		quit(1)
		return
	var ps = sync_script.new()
	root.add_child(ps)
	var api := StartupApi.new()
	var fs := StartupFirestore.new()
	root.add_child(api)
	root.add_child(fs)

	# A fast successful probe is the complete login pass: one bounded read,
	# one source decision, and no hidden background pass.
	_reset(ps, api, fs, _payload(100), _payload(200), 200)
	api.default_load_reply = _server(_payload(200), 200, 1)
	await ps.begin_account_sync()
	await _wait_idle(ps)
	_check(api.load_calls.size() == 1, "fast API caused an extra load pass")
	if not api.load_calls.is_empty():
		_check(is_equal_approx(float(api.load_calls[0].get("timeout", 0.0)), 2.0), "fast probe timeout is not 2 s")
		_check(int(api.load_calls[0].get("max_retries", -1)) == 0, "fast probe must not retry")
	_check(ps.ask_calls == 1, "fast API path showed an unexpected number of dialogs")
	_check(api.save_calls.is_empty(), "identical fast snapshots caused an HTTP push")

	# Numeric representation, inventory-only and hidden-progress differences must
	# not open the source dialog in the new fast path either. The merged snapshot
	# is pushed without losing either side's hidden values.
	var local_inventory := _payload(100)
	local_inventory["Skins"] = {"owned": {"Turret_2T1": ["skin_a"]}, "selected": {"Turret_2T1": "skin_a"}}
	local_inventory["Cosmetics"] = {"owned_frames": ["frame_a"], "equipped_frame": "frame_a"}
	local_inventory["Mastery"] = {"mastery_damage_tower_session": [123, 0]}
	local_inventory["Turrets"] = {"Turret_1T1": {"have": true, "level": 2}}
	local_inventory["Promotion"] = {"level": 4}
	var cloud_inventory := local_inventory.duplicate(true)
	cloud_inventory["Resources"]["money"] = 100.0
	cloud_inventory["Resources"]["diamond"] = 10.0
	cloud_inventory["Skins"]["owned"]["Turret_2T1"] = ["skin_b"]
	cloud_inventory["Skins"]["selected"]["Turret_2T1"] = "skin_b"
	cloud_inventory["Cosmetics"]["owned_frames"] = ["frame_b"]
	cloud_inventory["Cosmetics"]["equipped_frame"] = "frame_b"
	cloud_inventory["Mastery"] = {"mastery_damage_tower_session": [45, 0]}
	cloud_inventory["Turrets"] = {"Turret_1T1": {"have": true, "level": 1}}
	cloud_inventory["Promotion"] = {"level": 2}
	_reset(ps, api, fs, local_inventory, cloud_inventory, 200)
	api.default_load_reply = _server(cloud_inventory, 200, 1)
	await ps.begin_account_sync()
	await _wait_idle(ps)
	_check(ps.ask_calls == 0, "numeric/inventory-only difference opened a dialog")
	_check(api.load_calls.size() == 1, "inventory fast path made an extra API pass")
	_check(api.save_calls.size() == 1, "merged inventory was not pushed")
	var merged_skins: Array = ps.local_payload.get("Skins", {}).get("owned", {}).get("Turret_2T1", [])
	_check(merged_skins.has("skin_a") and merged_skins.has("skin_b"), "startup path lost a skin during merge")
	var merged_frames: Array = ps.local_payload.get("Cosmetics", {}).get("owned_frames", [])
	_check(merged_frames.has("frame_a") and merged_frames.has("frame_b"), "startup path lost a cosmetic during merge")
	_check(int(ps.local_payload.get("Mastery", {}).get("mastery_damage_tower_session", [0])[0]) == 123, "startup path lost hidden mastery")
	_check(int(ps.local_payload.get("Turrets", {}).get("Turret_1T1", {}).get("level", 0)) == 2, "startup path lost hidden tower progress")
	_check(int(ps.local_payload.get("Promotion", {}).get("level", 0)) == 4, "startup path lost hidden promotion progress")
	var pushed_inventory: Variant = JSON.parse_string(str(api.save_calls[0].get("payload", {}).get("payload", ""))) if not api.save_calls.is_empty() else null
	var pushed_dict: Dictionary = pushed_inventory if pushed_inventory is Dictionary else {}
	var pushed_skins: Array = pushed_dict.get("Skins", {}).get("owned", {}).get("Turret_2T1", [])
	var pushed_frames: Array = pushed_dict.get("Cosmetics", {}).get("owned_frames", [])
	_check(pushed_skins.has("skin_a") and pushed_skins.has("skin_b"), "HTTP push lost a merged skin")
	_check(pushed_frames.has("frame_a") and pushed_frames.has("frame_b"), "HTTP push lost a merged cosmetic")

	# A slow probe first completes the Firebase-only choice/write. The full
	# retrying API pass is deliberately delayed so we can inspect the boundary.
	_reset(ps, api, fs, _payload(100), _payload(200), 200)
	ps.next_source = "local"
	api.load_replies = [
		{"ok": false, "error": "network_error_test"},
		_server(_payload(200), 200, 1),
	]
	api.load_delays = [0.01, 0.15]
	await ps.begin_account_sync()
	_check(ps.ask_calls == 1, "Firebase-first phase did not ask exactly once")
	_check(api.save_calls.is_empty(), "Firebase-only phase pushed to HTTP API")
	_check(await _wait_for_load(api, 2), "background API pass did not start")
	_check(api.save_calls.is_empty(), "HTTP push happened before background load completed")
	await _wait_idle(ps)
	_check(api.load_calls.size() == 2, "background pass did not perform one full load")
	if api.load_calls.size() >= 2:
		_check(is_equal_approx(float(api.load_calls[1].get("timeout", 0.0)), 15.0), "background load lost normal timeout")
		_check(int(api.load_calls[1].get("max_retries", -1)) == 3, "background load lost normal retry policy")
	_check(ps.ask_calls == 1, "background pass repeated the same source dialog")
	_check(api.save_calls.size() == 1, "background pass did not reconcile HTTP snapshot")
	_check(int(ps.local_payload.get("Resources", {}).get("money", 0)) == 100, "background pass overwrote the chosen local progress")

	# Keep the cloud snapshot unchanged when the first Firebase write fails.
	# The background pass must reuse the already-made local choice instead of
	# showing the same real local/cloud difference a second time.
	_reset(ps, api, fs, _payload(100), _payload(200), 200)
	ps.next_source = "local"
	fs.col.fail_update = true
	api.load_replies = [
		{"ok": false, "error": "network_error_test"},
		_server(_payload(200), 200, 1),
	]
	api.load_delays = [0.01, 0.15]
	await ps.begin_account_sync()
	_check(ps.ask_calls == 1, "Firebase-first choice was not recorded")
	_check(api.save_calls.is_empty(), "failed Firebase write caused an early HTTP push")
	fs.col.fail_update = false
	_check(await _wait_for_load(api, 2), "background pass after Firebase failure did not start")
	_check(api.save_calls.is_empty(), "HTTP push escaped before the background response")
	await _wait_idle(ps)
	_check(ps.ask_calls == 1, "same cloud snapshot caused a repeated source dialog")
	_check(int(ps.local_payload.get("Resources", {}).get("money", 0)) == 100, "reused choice did not preserve local progress")
	_check(api.save_calls.size() == 1, "background pass did not finish the deferred HTTP write")

	# The no-dialog entry uses the same two-phase strategy. A newer server
	# snapshot must be applied only by the delayed background pass; since the
	# server already has that snapshot, only Firebase needs catch-up.
	_reset(ps, api, fs, _payload(100), _payload(200), int(Time.get_unix_time_from_system()) - 100)
	ps.ask_enabled = false
	var now := int(Time.get_unix_time_from_system())
	api.load_replies = [
		{"ok": false, "error": "network_error_test"},
		_server(_payload(300), now + 100, 2),
	]
	api.load_delays = [0.01, 0.15]
	await ps.pull_and_merge()
	_check(api.save_calls.is_empty(), "Firebase-only merge pushed to HTTP API")
	_check(await _wait_for_load(api, 2), "background merge did not start")
	_check(api.save_calls.is_empty(), "background merge pushed before its load completed")
	await _wait_idle(ps)
	_check(api.load_calls.size() == 2, "background merge did not perform one full load")
	_check(api.save_calls.is_empty(), "background merge pushed a snapshot the server already had")
	_check(int(ps.local_payload.get("Resources", {}).get("money", 0)) == 300, "background merge chose the wrong snapshot")
	var stored_merge: Variant = JSON.parse_string(str(fs.col.stored.get("progress", "")))
	_check(stored_merge is Dictionary and int((stored_merge as Dictionary).get("Resources", {}).get("money", 0)) == 300, "background merge did not update Firebase")

	# If both channels are unavailable, neither phase may overwrite the local
	# save or report a cloud write as successful.
	_reset(ps, api, fs, _payload(100), {}, 0)
	ps.ask_enabled = false
	fs.col.fail_read = true
	api.load_replies = [
		{"ok": false, "error": "network_error_test"},
		{"ok": false, "error": "network_error_test"},
	]
	api.load_delays = [0.01, 0.1]
	await ps.begin_account_sync()
	await _wait_idle(ps)
	_check(bool(ps.cloud_read_blocked), "both channels down did not block cloud writes")
	_check(int(ps.local_payload.get("Resources", {}).get("money", 0)) == 100, "both channels down changed the local save")
	_check(api.save_calls.is_empty(), "both channels down attempted an HTTP push")
	_check(fs.col.update_calls == 0 and fs.col.add_calls == 0, "unverified Firebase state was overwritten")

	# A delayed probe must serialize duplicate logins and suppress automatic
	# dirty pushes until the Firebase-first decision has had a chance to run.
	_reset(ps, api, fs, _payload(100), _payload(200), 200)
	api.default_load_reply = _server(_payload(200), 200, 1)
	api.load_delays = [0.12]
	ps._dirty = true
	ps._debounce_left = 0.0
	ps._push_failed = false
	ps._last_pushed_signature = ""
	ps.last_cloud_revision = 0
	ps.cloud_read_blocked = false
	ps.fs_push_pending = false
	ps.begin_account_sync()
	ps.begin_account_sync()
	_check(await _wait_for_load(api, 1), "startup probe did not start")
	await create_timer(0.03).timeout
	_check(api.save_calls.is_empty(), "dirty push escaped during the startup probe")
	await _wait_idle(ps)
	_check(api.load_calls.size() == 1, "duplicate login started a second probe")
	_check(ps.ask_calls == 1, "duplicate login produced a second dialog")
	_check(api.save_calls.is_empty(), "startup guard changed the identical-snapshot push behavior")

	# Cancel between scheduling and the next frame, then schedule a new login.
	# The old coroutine must not clear the new scheduler's guard or start a
	# second full pass.
	_reset(ps, api, fs, _payload(100), _payload(200), 200)
	api.default_load_reply = _server(_payload(200), 200, 1)
	api.load_delays = [0.05]
	ps._start_background_account_sync()
	ps.cancel()
	ps._start_background_account_sync()
	_check(await _wait_for_load(api, 1), "new scheduler did not start after cancel")
	await _wait_idle(ps)
	_check(api.load_calls.size() == 1, "cancelled scheduler started a stale full pass")
	_check(not bool(ps._background_sync_scheduled), "scheduler guard remained stuck after cancel")

	# A switched account must keep the guest slot excluded for the entire
	# two-phase login. write_last_account() runs after the Firebase-only pass;
	# recomputing is_account_switch() in the background must not re-enable it.
	var switched_script: Script = load("res://Tests/guest_switch_fake.gd")
	if switched_script == null:
		_check(false, "cannot load guest-switch fake")
	else:
		var data_manager = root.get_node_or_null("DataManager")
		if data_manager == null:
			_check(false, "guest-switch probe requires DataManager")
		else:
			var previous_data: Variant = data_manager.get("data")
			data_manager.set("data", _payload(200))
			var switched = switched_script.new()
			root.add_child(switched)
			_reset(switched, api, fs, _payload(200), _payload(200), 200)
			switched.guest_payload = _payload(100)
			switched.last_account = "other_uid"
			switched.local_payload = _payload(200)
			switched.allow_guest_calls.clear()
			api.load_replies = [
				{"ok": false, "error": "network_error_test"},
				_server(_payload(200), 200, 1),
			]
			api.load_delays = [0.01, 0.01]
			await switched.begin_account_sync()
			await _wait_idle(switched)
			_check(switched.ask_calls == 0, "background pass re-enabled guest progress after an account switch")
			_check(switched.allow_guest_calls.size() >= 2 and not bool(switched.allow_guest_calls[0]), "first switched pass did not exclude guest data")
			for allow_guest in switched.allow_guest_calls:
				_check(not bool(allow_guest), "a later pass re-enabled guest data during account-switch reconciliation")
			# The same guard must also hold when the fast API probe succeeds:
			# there is no background pass, but guest data is still excluded.
			_reset(switched, api, fs, _payload(200), _payload(200), 200)
			switched.guest_payload = _payload(100)
			switched.last_account = "other_uid"
			switched.local_payload = _payload(200)
			switched.allow_guest_calls.clear()
			api.default_load_reply = _server(_payload(200), 200, 1)
			await switched.begin_account_sync()
			await _wait_idle(switched)
			_check(switched.ask_calls == 0, "fast switched pass offered guest progress")
			_check(switched.allow_guest_calls.size() == 1 and not bool(switched.allow_guest_calls[0]), "fast switched pass did not exclude guest data")
			_check(api.load_calls.size() == 1, "fast switched pass started an unexpected background pass")

			# A normal account must keep the existing guest-merge behavior. This
			# guards against fixing the switched-account bug by disabling guests
			# globally: the first pass may still ask when guest data differs.
			_reset(switched, api, fs, _payload(200), _payload(200), 200)
			switched.guest_payload = _payload(100)
			switched.last_account = "guest"
			switched.local_payload = _payload(200)
			switched.allow_guest_calls.clear()
			api.default_load_reply = _server(_payload(200), 200, 1)
			await switched.begin_account_sync()
			await _wait_idle(switched)
			_check(switched.allow_guest_calls.size() == 1 and bool(switched.allow_guest_calls[0]), "normal account lost guest merging")
			_check(switched.ask_calls == 1, "normal guest difference did not produce the expected choice")

			# Legacy mode intentionally keeps its old behavior: a differing
			# snapshot can produce a choice on each explicit login. The new
			# two-phase guard must not change that contract.
			_reset(switched, api, fs, _payload(200), _payload(200), 200)
			switched._startup_firebase_first_enabled = false
			switched.guest_payload = _payload(100)
			switched.last_account = "guest"
			switched.local_payload = _payload(200)
			switched.allow_guest_calls.clear()
			api.default_load_reply = _server(_payload(200), 200, 1)
			await switched.begin_account_sync()
			await switched.begin_account_sync()
			_check(switched.ask_calls == 2, "legacy explicit logins no longer ask for each differing snapshot")
			_check(api.load_calls.size() == 2, "legacy mode unexpectedly started a second-phase API pass")

			switched.queue_free()
			data_manager.set("data", previous_data)

	fs.col.free_documents()
	ps.queue_free()
	fs.queue_free()
	api.queue_free()
	await process_frame
	if not ok:
		quit(1)
		return
	print("STARTUP_FIREBASE_FIRST OK fast_single_pass=1 slow_firebase_first=1 no_http_push_in_firebase_phase=1 background_retry_policy=1 no_repeat_dialog=1 chosen_source_preserved=1 background_merge=1 both_channels_down_protected=1 same_snapshot_choice_reuse=1 inventory_merge_push=1 numeric_no_dialog=1 hidden_summary_fast_path=1 startup_guard=1 cancel_scheduler_race=1 account_switch_guest_guard=1 fast_switch_guest_guard=1 normal_guest_merge_preserved=1 legacy_choice_preserved=1")
	quit(0)
