extends SceneTree

class SlowCollection:
	extends RefCounted
	var delay: float = 1.0
	var calls: int = 0

	func get_doc(_document_id: String, _from_cache: bool = false, _is_listener: bool = false) -> Variant:
		calls += 1
		await Engine.get_main_loop().create_timer(delay).timeout
		return null

class FastCollection:
	extends RefCounted
	func get_doc(_document_id: String, _from_cache: bool = false, _is_listener: bool = false) -> Variant:
		return "profile-doc"

func _init() -> void:
	_run.call_deferred()

func _run() -> void:
	await process_frame
	await process_frame
	var net_script: Script = load("res://Systems/FriendsNet.gd")
	var owner := Node.new()
	root.add_child(owner)
	var net = net_script.new()
	net.owner_node = owner
	var slow := SlowCollection.new()
	var started := Time.get_ticks_msec()
	var timeout_result: Dictionary = await net.get_doc_result_timed(slow, "slow_uid", 0.05)
	var elapsed := Time.get_ticks_msec() - started
	var valid := not bool(timeout_result.get("completed", true))
	valid = valid and timeout_result.get("doc", null) == null
	valid = valid and elapsed < 500
	var fast := FastCollection.new()
	var fast_result: Dictionary = await net.get_doc_result_timed(fast, "fast_uid", 0.05)
	valid = valid and bool(fast_result.get("completed", false))
	valid = valid and str(fast_result.get("doc", "")) == "profile-doc"
	# Drain the deliberately late read before exiting; the timeout result has
	# already been returned, but its owned fetch must finish and free itself.
	await create_timer(1.2).timeout
	owner.queue_free()
	await process_frame
	if not valid:
		print("PROBE FAIL: profile read timeout wrapper regression elapsed=", elapsed, " result=", timeout_result)
		quit(1)
		return
	print("AUTH_PROFILE_TIMEOUT OK timeout=1 fast_result=1 elapsed_ms=%d" % elapsed)
	quit(0)
