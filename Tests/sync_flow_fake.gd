extends "res://Systems/ProgressSync.gd"
## Тестовый двойник ProgressSync: сеть и файловые слоты заменены in-memory.
## Используется только Tests/sync_flow_probe.gd.

var fake_api: Node
var fake_uid: String = "sync-flow-uid"
var fake_server_reply: Dictionary = {}
var fake_fs_state: Dictionary = {}
var local_payload: Dictionary = {}
var next_source: String = "cloud"
var ask_calls: int = 0
var push_calls: int = 0
var push_signature_at_call: String = ""
var push_dirty_at_call: bool = false
var applied_payload: Dictionary = {}

func _ready() -> void:
	# Existing flow tests exercise one full synchronization pass. The production
	# Firebase-first wrapper is covered by a dedicated startup probe.
	_startup_firebase_first_enabled = false

func reset_for_account() -> void:
	session_generation += 1
	_dirty = false
	_debounce_left = 0.0
	_last_pushed_signature = ""
	cloud_read_blocked = false
	_push_failed = false
	_fs_read_verified = true
	fs_push_pending = false
	last_cloud_revision = 0
	last_cloud_ts = 0
	local_updated_at = 0

func _api() -> Node:
	return fake_api

func _uid() -> String:
	return fake_uid

func _request_progress_state() -> Dictionary:
	return fake_server_reply

func _fs_load_state(_uid: String) -> Dictionary:
	_fs_read_verified = bool(fake_fs_state.get("ok", false))
	return fake_fs_state

func _load_meta() -> void:
	pass

func _save_meta() -> void:
	pass

func write_last_account(_uid: String) -> void:
	pass

func is_account_switch(_uid: String) -> bool:
	return false

func can_ask_source() -> bool:
	return true

func best_local_payload(_allow_guest: bool = true) -> Dictionary:
	if local_payload.is_empty():
		return {}
	return {"payload": local_payload.duplicate(true), "slug": "", "guest": false}

func collect() -> Dictionary:
	return local_payload.duplicate(true)

func apply_snapshot(payload: Dictionary, cloud_ts: int = 0, _preserve_local_only: bool = true) -> bool:
	if payload.is_empty():
		return false
	local_payload = payload.duplicate(true)
	applied_payload = payload.duplicate(true)
	_dirty = false
	_last_pushed_signature = ""
	last_cloud_ts = cloud_ts
	local_updated_at = cloud_ts if cloud_ts > 0 else int(Time.get_unix_time_from_system())
	return true

func apply_progress(payload: Dictionary) -> bool:
	if payload.is_empty():
		return false
	local_payload = payload.duplicate(true)
	applied_payload = payload.duplicate(true)
	_dirty = false
	return true

func ask_progress_source(_local_payload: Dictionary, _cloud_payload: Dictionary, _cloud_ts: int = 0) -> String:
	ask_calls += 1
	return next_source

func push_progress(_manual: bool = false) -> void:
	push_calls += 1
	push_signature_at_call = _last_pushed_signature
	push_dirty_at_call = _dirty

## Входная сверка завершается полной записью (сервер + Firebase):
## для flow-пробы это тот же «push» с теми же сигнатурными ожиданиями.
func push_progress_full() -> void:
	push_calls += 1
	push_signature_at_call = _last_pushed_signature
	push_dirty_at_call = _dirty

func report_cloud_problem_once() -> void:
	pass

func _remove_slot_file(_slug: String) -> void:
	pass
