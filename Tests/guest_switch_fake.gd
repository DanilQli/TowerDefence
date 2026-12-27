extends "res://Systems/ProgressSync.gd"

# Offline double for the account-switch boundary. It keeps the production
# best_local_payload()/merge_progress() implementation and controls only the
# slot reads, account marker, and cloud boundaries.
var fake_api: Node
var fake_fs: Node
var fake_uid: String = "audit_uid"
var local_payload: Dictionary = {"Resources": {"money": 123, "diamond": 4}}
var ask_enabled: bool = false
var next_source: String = "cloud"
var ask_calls: int = 0
var guest_payload: Dictionary = {}
var last_account: String = "other_uid"
var allow_guest_calls: Array = []

func _ready() -> void:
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

func report_cloud_problem_once() -> void:
	pass

func can_ask_source() -> bool:
	return ask_enabled

func ask_progress_source(_local_payload: Dictionary, _cloud_payload: Dictionary, _cloud_ts: int = 0) -> String:
	ask_calls += 1
	return next_source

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

func best_local_payload(allow_guest: bool = true) -> Dictionary:
	allow_guest_calls.append(allow_guest)
	return super.best_local_payload(allow_guest)

func read_slot_payload(slug: String) -> Dictionary:
	if slug == GUEST_SLOT:
		return guest_payload.duplicate(true)
	return {}

func _slot_updated_at(_slug: String) -> int:
	# Make the guest slot newer so the production merge really selects its
	# resources when allow_guest becomes true again.
	return 1000

func is_account_switch(_uid: String) -> bool:
	return not last_account.is_empty() and last_account != "guest" and last_account != fake_uid

func write_last_account(uid: String) -> void:
	last_account = uid

func _remove_slot_file(_slug: String) -> void:
	pass
