extends "res://Systems/ApiClient.gd"
## In-memory ApiClient double. It exercises the real retry loop without an
## HTTPRequest, a token from Firebase, or any network/cloud data.

var replies: Array = []
var attempts: int = 0
var timeouts: Array = []


func _ready() -> void:
	# Do not resolve the production server URL or initialize UI state.
	pass


func _auth_token() -> String:
	return "offline-retry-probe"


func _call_once(_path: String, _payload: Dictionary, timeout_s: float, _token: String) -> Dictionary:
	attempts += 1
	timeouts.append(timeout_s)
	await Engine.get_main_loop().process_frame
	if replies.is_empty():
		return {"ok": false, "error": "network_error_test"}
	var reply: Variant = replies.pop_front()
	return reply if reply is Dictionary else {"ok": false, "error": "network_error_test"}


func _show_banner(_text: String, _color: Color) -> void:
	# The retry policy is under test; no UI banner is needed in headless CI.
	pass
