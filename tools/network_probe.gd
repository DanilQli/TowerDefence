extends Node
## Живая проба всех семейств сетевых запросов:
##  A) реальные клиентские потоки (ClanDialog, FriendChat) — без 405/415/0;
##  B) прямые POST-конвенции шлюза без токена — ждём 401 (не 405);
##  C) живой Firebase-токен (signUp → все семьи → delete);
##  D) WebSocket-хендшейк PvP.

const GATEWAY := "https://towerdefence.alwaysdata.net"
const FB_KEY := "AIzaSyA5MncgZNDb0wnYoPPPzZZZ-1-506ML-CY"
const ClanDialogScript = preload("res://Systems/ClanDialog.gd")
const FriendChatScript = preload("res://Systems/FriendChatDialog.gd")

var fails: Array[String] = []
var _cb_fired: bool = false


func _ready() -> void:
	var host := Control.new()
	host.name = "Host"
	host.set_anchors_preset(Control.PRESET_FULL_RECT)
	add_child(host)
	await get_tree().process_frame

	# ---------- A1. ClanDialog: полный клиентский поток (входа нет → 401-путь)
	ClanDialogScript.open(host, true)
	await get_tree().create_timer(6.0, false).timeout
	var dlg: Node = host.get_node_or_null("ClanDialog")
	if dlg == null:
		_fail("clan_dialog_missing")
	else:
		var bad405 := false
		var saw_signin := false
		for n in _all_nodes(dlg):
			if n is Label:
				var t: String = (n as Label).text
				if "405" in t:
					bad405 = true
					_report("clan_dialog_status", -1, "contains405: " + t)
				if "Sign in to open your clan" in t or "Войдите в аккаунт, чтобы открыть клан" in t:
					saw_signin = true
		if bad405:
			_fail("clan_dialog_405")
		elif not saw_signin:
			# 401-путь должен дойти до сообщения о входе (не «недоступен»)
			_fail("clan_dialog_no_signin_message")
		else:
			_report("clan_dialog_flow", 200, "signin message ok")

	# ---------- A2. FriendChat: колбэк fetch_recent_conversations должен отработать
	FriendChatScript.fetch_recent_conversations(host, "probe_uid_dummy", func(_items: Array) -> void:
		_cb_fired = true)
	await get_tree().create_timer(6.0, false).timeout
	if not _cb_fired:
		_fail("friendchat_callback_not_fired")
	else:
		_report("friendchat_fetch", 200, "callback ok")

	# ---------- B. Без токена: шлюз обязан отвечать 401, а не 405/415/0
	await _check_post("clan_my_notoken", GATEWAY + "/api/clan/my", "", "{}", [401])
	await _check_post("clan_search_notoken", GATEWAY + "/api/clan/search", "",
		JSON.stringify({"q": "", "type": "", "region": ""}), [401])
	await _check_post("promo_notoken", GATEWAY + "/api/promo/redeem", "",
		JSON.stringify({"code": "PROBECODE1"}), [401])
	# Чат задеплоен: без токена — строгий 401 (роут существует, auth требует Bearer).
	await _check_post("chat_conv_notoken", GATEWAY + "/api/chat/conversations", "",
		JSON.stringify({"limit": 3}), [401])

	# ---------- C. Живой токен Firebase
	var tok: String = await _fb_signup()
	if tok.is_empty():
		_fail("fb_signup")
	else:
		await _check_post("clan_my", GATEWAY + "/api/clan/my", tok, "{}", [200])
		await _check_post("clan_search", GATEWAY + "/api/clan/search", tok,
			JSON.stringify({"q": "", "type": "", "region": ""}), [200])
		await _check_post("promo_redeem_bad", GATEWAY + "/api/promo/redeem", tok,
			JSON.stringify({"code": "PROBECODE1"}), [400])
		# Чат задеплоен (PostgreSQL): читаем списки, шлём сообщение — строго 200.
		await _check_post("chat_conv", GATEWAY + "/api/chat/conversations", tok,
			JSON.stringify({"limit": 3}), [200])
		await _check_post("chat_send", GATEWAY + "/api/chat/send", tok,
			JSON.stringify({"to_uid": "probe_no_such_uid", "from_nick": "probe", "text": "ping"}),
			[200])
		await _check_post("chat_messages", GATEWAY + "/api/chat/messages", tok,
			JSON.stringify({"peer_uid": "probe_no_such_uid", "limit": 5}), [200])
		await _check_post("profile_get", GATEWAY + "/api/profile/get", tok, "{}", [200])
		await _check_post("leaderboard_top", GATEWAY + "/api/leaderboard/top", tok,
			JSON.stringify({"limit": 3}), [200])
		await _check_post("glory_season", GATEWAY + "/api/glory/season", tok, "{}", [200, 400])
		await _check_post("referral_status", GATEWAY + "/api/referral/status", tok, "{}", [200, 400])
		await _check_post("session_touch", GATEWAY + "/api/session/touch", tok, "{}", [200, 400])
		# Analytics задеплоен: пустой батч — честный 400 invalid_events
		# (сервер не пишет пустые пакеты; клиент шлёт только непустые батчи).
		await _check_post("analytics_event", GATEWAY + "/api/analytics/event", tok,
			JSON.stringify({"events": []}), [400])
		# уборка тестового аккаунта
		await _fb_delete(tok)

	# ---------- D. WebSocket PvP: хендшейк
	var ws := WebSocketPeer.new()
	ws.connect_to_url("wss://towerdefence.alwaysdata.net")
	var opened := false
	for i in 120:
		ws.poll()
		if ws.get_ready_state() == WebSocketPeer.STATE_OPEN:
			opened = true
			break
		if ws.get_ready_state() == WebSocketPeer.STATE_CLOSED:
			break
		await get_tree().create_timer(0.05, false).timeout
	ws.close()
	if opened:
		_report("pvp_ws_handshake", 101, "open")
	else:
		_fail("pvp_ws_handshake")

	if fails.is_empty():
		print("NETWORK_PROBE_ALL_PASS")
		get_tree().quit(0)
	else:
		print("NETWORK_PROBE_FAILS ", fails)
		get_tree().quit(1)


func _check_post(name: String, url: String, token: String, body: String, expect: Array) -> void:
	var req := HTTPRequest.new()
	req.timeout = 8.0
	req.process_mode = Node.PROCESS_MODE_ALWAYS
	add_child(req)
	var hdrs := PackedStringArray(["Content-Type: application/json"])
	if not token.is_empty():
		hdrs.append("Authorization: Bearer " + token)
	var err := request_send(req, url, hdrs, body)
	if err != OK:
		_report(name, -1, "send_err=%d" % err)
		_fail(name)
		req.queue_free()
		return
	var resp: Array = await req.request_completed
	req.queue_free()
	var code: int = int(resp[1])
	_report(name, code, "")
	if code == 0 or code == 405 or code == 415:
		_fail(name)
		return
	if not (code in expect):
		_fail(name)


func request_send(req: HTTPRequest, url: String, hdrs: PackedStringArray, body: String) -> int:
	return req.request(url, hdrs, HTTPClient.METHOD_POST, body)


func _fb_signup() -> String:
	var req := HTTPRequest.new()
	req.timeout = 10.0
	add_child(req)
	req.request("https://identitytoolkit.googleapis.com/v1/accounts:signUp?key=" + FB_KEY,
		PackedStringArray(["Content-Type: application/json"]),
		HTTPClient.METHOD_POST, JSON.stringify({"returnSecureToken": true}))
	var resp: Array = await req.request_completed
	req.queue_free()
	if int(resp[1]) != 200:
		return ""
	var parsed: Variant = JSON.parse_string((resp[3] as PackedByteArray).get_string_from_utf8())
	if parsed is Dictionary:
		return str((parsed as Dictionary).get("idToken", ""))
	return ""


func _fb_delete(token: String) -> void:
	var req := HTTPRequest.new()
	req.timeout = 10.0
	add_child(req)
	req.request("https://identitytoolkit.googleapis.com/v1/accounts:delete?key=" + FB_KEY,
		PackedStringArray(["Content-Type: application/json"]),
		HTTPClient.METHOD_POST, JSON.stringify({"idToken": token}))
	await req.request_completed
	req.queue_free()


func _report(name: String, code: int, note: String) -> void:
	print("NET ", name, " code=", code, (" " + note) if note != "" else "")


func _fail(name: String) -> void:
	fails.append(name)


func _all_nodes(root: Node) -> Array:
	var out: Array = []
	var stack: Array = [root]
	while not stack.is_empty():
		var n: Node = stack.pop_back()
		out.append(n)
		for c in n.get_children():
			stack.append(c)
	return out
