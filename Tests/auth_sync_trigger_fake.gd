extends "res://Systems/AuthService.gd"
## Test double loaded after autoloads are ready; stops before profile/network I/O.

var checks: Array[bool] = []
var refresh_flags: Array[bool] = []


func _ready() -> void:
	pass


func _save_session() -> void:
	pass


func _check_or_create_profile(check_cloud: bool = true) -> void:
	checks.append(check_cloud)


func _refresh_profile_and_progress(sync_progress: bool = true) -> void:
	refresh_flags.append(sync_progress)


func _finish_ready(_firestore_ok: bool) -> void:
	pass
