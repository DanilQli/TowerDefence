extends SceneTree
## Verifies the auth flag without opening a profile/network flow. The test double
## stops immediately after _on_auth_success has propagated check_cloud.

func _init() -> void:
	_run.call_deferred()


func _run() -> void:
	await process_frame
	await process_frame
	var fake_script: Script = load("res://Tests/auth_sync_trigger_fake.gd")
	if fake_script == null:
		print("PROBE FAIL: cannot load auth sync test double")
		quit(1)
		return
	var probe = fake_script.new()
	# Empty uid makes FriendsService.load_for_user return before its deferred
	# refresh; no account or cloud data is touched by this probe.
	probe._on_auth_success({"uid": "", "is_anonymous": true}, false)
	probe._on_auth_success({"uid": "", "is_anonymous": true})
	# Exercise the real restoration entry point with the (removed) profile
	# refresh replaced by a recorder: restore must NOT refresh/reconcile at all.
	# The probe is outside the tree, so no auth wait can start.
	probe.is_authenticated = true
	probe.is_guest = false
	probe.current_user = {"uid": ""}
	probe._plugin_auth = null
	probe._plugin_token_refreshed = true
	var auth_node := Node.new()
	await probe._restore_plugin_session(auth_node, false)
	auth_node.free()
	var valid: bool = probe.checks.size() == 2 \
		and not probe.checks[0] and probe.checks[1] \
		and probe.refresh_flags.is_empty()
	var received: Array = probe.checks.duplicate()
	var refresh_received: Array = probe.refresh_flags.duplicate()
	probe.free()
	if not valid:
		print("PROBE FAIL: auth cloud flags were not propagated: ", received, " refresh=", refresh_received)
		quit(1)
		return
	print("AUTH_SYNC_TRIGGER OK restore_false=1 explicit_default_true=1 restore_entry_no_refresh=1")
	quit(0)
