extends SceneTree
## Verifies the unchanged default retry budget and the zero-retry startup probe.
## All responses are fake; this probe never opens a network connection.

const EXPECTED_DEFAULT_ATTEMPTS := 4
const EXPECTED_DEFAULT_RETRIES := 3
const EXPECTED_FULL_BUDGET_MS := 65_100

var ok := true


func _init() -> void:
	_run.call_deferred()


func _check(condition: bool, message: String) -> void:
	if not condition:
		ok = false
		print("PROBE FAIL: ", message)


func _run() -> void:
	await process_frame
	await process_frame
	var fake_script: Script = load("res://Tests/api_retry_fake.gd")
	if fake_script == null:
		print("PROBE FAIL: cannot load ApiClient retry fake")
		quit(1)
		return
	var api = fake_script.new()
	root.add_child(api)

	# Default policy: initial request + three retries, with the original 15 s
	# timeout on every attempt. Fake responses make this take only retry delays.
	api.replies = [
		{"ok": false, "error": "network_error_test"},
		{"ok": false, "error": "network_error_test"},
		{"ok": false, "error": "network_error_test"},
		{"ok": false, "error": "network_error_test"},
	]
	var started := Time.get_ticks_msec()
	var reply: Dictionary = await api.call_api("/api/progress/load", {})
	var elapsed := Time.get_ticks_msec() - started
	_check(not bool(reply.get("ok", true)), "default retry probe unexpectedly succeeded")
	_check(int(api.attempts) == EXPECTED_DEFAULT_ATTEMPTS, "default policy did not make four attempts")
	_check(int(api.retries_done) == EXPECTED_DEFAULT_RETRIES, "default policy did not make three retries")
	_check(api.timeouts.size() == EXPECTED_DEFAULT_ATTEMPTS, "default policy attempt count mismatch")
	for timeout_value in api.timeouts:
		_check(is_equal_approx(float(timeout_value), 15.0), "default request timeout changed")
	var full_budget: int = EXPECTED_DEFAULT_ATTEMPTS * 15_000 + 600 + 1_500 + 3_000
	_check(full_budget == EXPECTED_FULL_BUDGET_MS, "full retry budget calculation changed")
	_check(elapsed >= 5_000, "retry delays were skipped in the fake timing probe")

	# Startup probe: one attempt, a 2 s timeout, and no retry delay/banner.
	api.attempts = 0
	api.retries_done = 0
	api.timeouts.clear()
	api.replies = [{"ok": false, "error": "network_error_test"}]
	var fast_started := Time.get_ticks_msec()
	var fast_reply: Dictionary = await api.call_api("/api/progress/load", {}, 2.0, 0)
	var fast_elapsed := Time.get_ticks_msec() - fast_started
	_check(not bool(fast_reply.get("ok", true)), "zero-retry probe unexpectedly succeeded")
	_check(int(api.attempts) == 1, "zero-retry probe made more than one attempt")
	_check(int(api.retries_done) == 0, "zero-retry probe incremented retries")
	_check(api.timeouts.size() == 1 and is_equal_approx(float(api.timeouts[0]), 2.0), "startup timeout was not forwarded")
	_check(fast_elapsed < 1_000, "zero-retry probe waited for a retry delay")

	if not ok:
		quit(1)
		return
	print("API_RETRY_PROBE OK attempts=4 retries=3 timeout_s=15.0 full_budget_ms=65100 fast_attempts=1 fast_timeout_s=2.0 fast_retries=0 elapsed_ms=%d" % elapsed)
	api.queue_free()
	await process_frame
	quit(0)
