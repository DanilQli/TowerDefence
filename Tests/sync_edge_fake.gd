extends "res://Systems/ProgressSync.gd"

var fake_api: Node
var fake_fs: Node
var fake_uid: String = "audit_uid"
var local_payload: Dictionary = {"Resources": {"money": 123, "diamond": 4}}
var ask_enabled: bool = false
var next_source: String = "cloud"
var ask_calls: int = 0
var manual_meta: Dictionary = {}

func _ready() -> void:
	# Keep the established edge scenarios on their original single-pass flow.
	_startup_firebase_first_enabled = false

func _api() -> Node:
	return fake_api

func _uid() -> String:
	return fake_uid

func _firestore_node() -> Variant:
	return fake_fs

func collect() -> Dictionary:
	return local_payload.duplicate(true)

func _load_meta() -> void:
	pass

func _save_meta() -> void:
	pass

func _read_manual_upload_meta(slug: String = "") -> Variant:
	var key := slug if not slug.is_empty() else _manual_upload_slug()
	if not manual_meta.has(key):
		return null
	return (manual_meta[key] as Dictionary).duplicate(true)

func _write_manual_upload_meta(payload: Dictionary, slug: String = "") -> bool:
	var key := slug if not slug.is_empty() else _manual_upload_slug()
	manual_meta[key] = payload.duplicate(true)
	return true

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
	local_payload = payload.duplicate(true)
	_dirty = false
	return true

func apply_snapshot(payload: Dictionary, cloud_ts: int = 0, _preserve_local_only: bool = true) -> bool:
	if payload.is_empty():
		return false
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
