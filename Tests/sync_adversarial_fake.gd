extends "res://Systems/ProgressSync.gd"
## In-memory transport/Firestore double for the adversarial probe.
## Manual-upload metadata deliberately uses the real AccountStorage so the
## probe also covers per-account persistence across instances.

var fake_api: Node
var fake_fs: Node
var fake_uid: String = "adv_uid"
var local_payload: Dictionary = {"Resources": {"money": 123, "diamond": 4}}
var ask_enabled: bool = false
var next_source: String = "cloud"
var ask_calls: int = 0
var apply_calls: int = 0
var applied_payload: Dictionary = {}
var manual_result: Dictionary = {}
var manual_done: bool = false
var fs_result: Dictionary = {}
var fs_done: bool = false

func _ready() -> void:
	# Keep these probes on the legacy single-pass entry point. The adversarial
	# cases below control each await explicitly.
	_startup_firebase_first_enabled = false

func _api() -> Node:
	return fake_api

func _uid() -> String:
	return fake_uid

func _firestore_node() -> Variant:
	return fake_fs

func collect() -> Dictionary:
	return local_payload.duplicate(true)

# Only progress_sync.json is disabled. manual_upload.json remains the real
# per-account file used by ProgressSync's production cooldown methods.
func _load_meta() -> void:
	pass

func _save_meta() -> void:
	pass

func report_cloud_problem_once() -> void:
	pass

func can_ask_source() -> bool:
	return ask_enabled

func ask_progress_source(_local_payload: Dictionary, _cloud_payload: Dictionary, _cloud_ts: int = 0) -> String:
	ask_calls += 1
	return next_source

func best_local_payload(_allow_guest: bool = true) -> Dictionary:
	if local_payload.is_empty():
		return {}
	return {"payload": local_payload.duplicate(true), "slug": "", "guest": false}

func apply_progress(payload: Dictionary) -> bool:
	if payload.is_empty():
		return false
	apply_calls += 1
	applied_payload = payload.duplicate(true)
	local_payload = payload.duplicate(true)
	_dirty = false
	return true

func apply_snapshot(payload: Dictionary, cloud_ts: int = 0, _preserve_local_only: bool = true) -> bool:
	if payload.is_empty():
		return false
	apply_calls += 1
	applied_payload = payload.duplicate(true)
	local_payload = payload.duplicate(true)
	last_cloud_ts = cloud_ts
	local_updated_at = cloud_ts if cloud_ts > 0 else int(Time.get_unix_time_from_system())
	_dirty = false
	return true

func write_last_account(_uid: String) -> void:
	pass

func is_account_switch(_uid: String) -> bool:
	return false

func _remove_slot_file(_slug: String) -> void:
	pass

## Start an upload without awaiting it in the test body. The wrapper lets the
## probe observe completion while another account operation is still pending.
func start_manual_upload() -> void:
	manual_done = false
	manual_result = {}
	manual_result = await upload_progress_manually()
	manual_done = true

## Start a raw Firestore read for stale-completion tests.
func start_fs_read(uid: String) -> void:
	fs_done = false
	fs_result = {}
	fs_result = await _fs_load_state(uid)
	fs_done = true
