extends Node
var errors := 0
func check(ok: bool, label: String) -> void:
	if ok: print("PASS: ",label)
	else:
		errors += 1
		printerr("FAIL: ",label)

func _texts(node: Node) -> String:
	var out := ""
	if node is Label:
		out += (node as Label).text + "\n"
	elif node is Button:
		out += (node as Button).text + "\n"
	for child in node.get_children():
		out += _texts(child)
	return out

func _wait_clan(dialog: Node, frames: int = 600) -> void:
	for i in frames:
		if not dialog._my_data.is_empty(): break
		await get_tree().process_frame

func _ready() -> void:
	# Let the normal empty Firebase session finish before injecting test auth.
	await get_tree().create_timer(0.4).timeout
	AuthService.current_user = {"uid":"godot-member", "is_registered":true}
	AuthService.is_authenticated = true
	AuthService.is_guest = false
	var fake := Node.new()
	fake.set_script(load("res://Tests/FakePromoAuth.gd"))
	fake.auth = {"localid":"godot-member", "idtoken":"member-token"}
	add_child(fake)
	AuthService._plugin_auth = fake
	var dialog := CanvasLayer.new()
	dialog.set_script(load("res://Systems/ClanDialog.gd"))
	add_child(dialog)
	await _wait_clan(dialog)
	check(not dialog._my_data.is_empty(), "authenticated GET loaded clan")
	check(dialog._economy_available, "server advertises experimental economy")
	# Вкладки участника клана: ровно «Участники» и «Чат».
	check(dialog._tab_names == ["members", "chat"], "member sees only members and chat tabs")
	check(dialog._active_tab == "members", "members tab opens by default")
	var clan: Dictionary = dialog._my_data["clan"]
	check(str(clan.get("name", "")) == "Test Clan", "clan profile loaded from server")
	check(str(clan.get("type", "")) in ["open", "closed", "invite"], "clan type comes from server")
	check(int(clan.get("max_members", 0)) == 50, "clan member limit from server")
	check(dialog._my_data.get("members", []).size() == 3, "all clan members listed")
	var roles_seen: Array = []
	for row in dialog._my_data.get("members", []):
		roles_seen.append(str(row.get("role", "")))
	check(roles_seen.has("owner") and roles_seen.has("officer") and roles_seen.has("veteran"), "server returns five-level roles")
	check(str(dialog._my_data["clan"].get("my_role", "")) == "officer", "my role comes from the server")
	var member_row: Dictionary = dialog._my_data["members"][0]
	check(member_row.has("trophies") and member_row.has("last_seen"), "member rows carry trophies and presence")
	check(dialog._content_box.get_child_count() > 0, "members tab rendered")
	# Код приглашения и права приходят с сервера.
	var code_seen: String = str(clan.get("invite_code", ""))
	check(code_seen.begins_with("#") and code_seen.length() == 8, "server issues an invite code")
	var can_seen: Dictionary = clan.get("can", {})
	check(bool(can_seen.get("invite", false)) and bool(can_seen.get("code", false)) == false, "member rights come from the server")
	# Системные плашки вступления живут в истории чата.
	var events_seen: Array = []
	for msg in dialog._my_data.get("messages", []):
		if str(msg.get("kind", "")) == "system":
			events_seen.append(str(msg.get("event", "")))
	check(events_seen.has("create") and events_seen.has("join"), "system join events stored")
	var avatar_ok: bool = true
	for msg in dialog._my_data.get("messages", []):
		if str(msg.get("kind", "chat")) == "chat" and not msg.has("avatar_id"):
			avatar_ok = false
	check(avatar_ok, "chat messages carry sender avatars")
	var requests: Array = dialog._my_data.get("requests", [])
	check(requests.size() == 1, "clan card request visible")
	if requests.size() == 1:
		var rid: int = int(requests[0].id)
		# Фикстура стенда уже могла отдать часть карт, поэтому проверяем прирост,
		# а не абсолютные числа.
		var cards_before: int = int(DataManager.tower_data["Turret_1T1"].get("cards", 0))
		var got_before: int = int(requests[0].get("got", 0))
		var donated_before: int = int(requests[0].get("my_donated", 0))
		check(int(requests[0].get("donor_limit", 0)) == 4, "server reports the donor limit")
		dialog._post_action("/api/clan/cards/donate", {"request_id":rid})
		for i in 500:
			if int(DataManager.tower_data["Turret_1T1"].get("cards", -1)) == cards_before - 1: break
			await get_tree().process_frame
		check(int(DataManager.tower_data["Turret_1T1"]["cards"]) == cards_before - 1, "donor inventory decremented from server snapshot")
		for i in 500:
			if not dialog._my_data.get("requests", []).is_empty() and int(dialog._my_data.requests[0].got) == got_before + 1: break
			await get_tree().process_frame
		check(int(dialog._my_data.requests[0].got) == got_before + 1, "request counter updated after transfer")
		check(int(dialog._my_data.requests[0].get("my_donated", 0)) == donated_before + 1, "server tracks my donations")
		var donors: Array = dialog._my_data.requests[0].get("donors", [])
		check(not donors.is_empty(), "donor list comes from the database")
	# Чат: отправка сообщения и его появление в ленте
	dialog._set_tab("chat")
	await get_tree().process_frame
	check(dialog._active_tab == "chat", "chat tab opens")
	check(dialog._footer_box.get_child_count() == 1, "chat footer has the message input")
	dialog._post_action("/api/clan/chat/send", {"nick":"Member", "text":"e2e привет"})
	for i in 500:
		var found := false
		for m in dialog._my_data.get("messages", []):
			if str(m.get("text", "")) == "e2e привет": found = true
		if found: break
		await get_tree().process_frame
	var has_msg := false
	for m in dialog._my_data.get("messages", []):
		if str(m.get("text", "")) == "e2e привет": has_msg = true
	check(has_msg, "chat message reached the server")
	# Switch accounts and verify the recipient gets the transferred card on GET.
	dialog.queue_free()
	await get_tree().process_frame
	AuthService.current_user = {"uid":"godot-owner", "is_registered":true}
	fake.auth = {"localid":"godot-owner", "idtoken":"owner-token"}
	var owner_dialog := CanvasLayer.new()
	owner_dialog.set_script(load("res://Systems/ClanDialog.gd"))
	add_child(owner_dialog)
	await _wait_clan(owner_dialog)
	check(not owner_dialog._my_data.is_empty(), "recipient clan loaded")
	# Получатель получил столько карт, сколько записано в заявке.
	var owner_req: Array = owner_dialog._my_data.get("requests", [])
	var owner_got: int = int(owner_req[0].get("got", 0)) if not owner_req.is_empty() else 0
	check(int(DataManager.tower_data["Turret_1T1"]["cards"]) == owner_got, "recipient inventory synced from server")
	check(owner_dialog._my_data["clan"].get("my_role") == "owner", "leader role from server")
	owner_dialog.queue_free()
	await get_tree().process_frame

	# --- Создание клана через вкладку «Создать» (новый аккаунт) ---
	AuthService.current_user = {"uid":"godot-new", "is_registered":true}
	fake.auth = {"localid":"godot-new", "idtoken":"new-token"}
	var original_levels: Array = DataManager.level_option.duplicate()
	var original_diamonds: int = DataManager.data_diamond
	DataManager.level_option.resize(5)
	DataManager.level_option[4] = true
	DataManager.data_diamond = 500
	# Снимок кошелька применяется только если он новее последнего: в тесте
	# аккаунты меняются, поэтому начинаем «с чистого листа» по ревизии.
	DataManager.data.erase("ServerEconomyRevision")
	var new_dialog := CanvasLayer.new()
	new_dialog.set_script(load("res://Systems/ClanDialog.gd"))
	add_child(new_dialog)
	await _wait_clan(new_dialog)
	# Баланс приходит с сервера — считаем от него, а не от клиентского значения.
	var diamonds_after_sync: int = DataManager.data_diamond
	check(new_dialog._my_data.get("clan") == null, "fresh account has no clan")
	check(new_dialog._tab_names == ["find", "create"], "no-clan account sees find and create tabs")
	# Поиск из вкладки «Найти»
	new_dialog._search_clans("Test")
	for i in 500:
		if not new_dialog._results.is_empty(): break
		await get_tree().process_frame
	var found_test_clan := false
	for item in new_dialog._results:
		if typeof(item) == TYPE_DICTIONARY and str(item.get("name", "")) == "Test Clan": found_test_clan = true
		if typeof(item) == TYPE_DICTIONARY and item.has("max_members"): pass
	check(found_test_clan, "search finds the clan through the gateway")
	new_dialog._set_tab("create")
	await get_tree().process_frame
	check(new_dialog._active_tab == "create", "create tab opens")
	new_dialog._emblem = "dragon"
	new_dialog._clan_type = "closed"
	new_dialog._region = "eu"
	new_dialog._render_active()
	await get_tree().process_frame
	new_dialog._form_desc.text = "Клан из e2e теста"
	new_dialog._form_trophies.text = "150"
	new_dialog._on_create_clan("E2E Clan")
	for i in 700:
		if new_dialog._my_data.get("clan") is Dictionary: break
		await get_tree().process_frame
	check(new_dialog._my_data.get("clan") is Dictionary, "clan created through the UI")
	if new_dialog._my_data.get("clan") is Dictionary:
		var created: Dictionary = new_dialog._my_data["clan"]
		check(str(created.get("name", "")) == "E2E Clan", "created clan name")
		check(str(created.get("type", "")) == "closed", "created clan type from the form")
		check(str(created.get("emblem", "")) == "dragon", "created clan emblem from the form")
		check(str(created.get("region", "")) == "eu", "created clan region from the form")
		check(int(created.get("required_trophies", 0)) == 150, "created clan trophies from the form")
		check(str(created.get("description", "")).begins_with("Клан из e2e"), "created clan description from the form")
		check(new_dialog._tab_names == ["members", "chat"], "tabs switch to member view after creation")
		check(DataManager.data_diamond == diamonds_after_sync - 100, "100 gems were charged by the server")
	# Чистим за собой: лидер выходит, клан удаляется.
	if new_dialog._my_data.get("clan") is Dictionary:
		new_dialog._post_action("/api/clan/leave", {})
		for i in 400:
			if new_dialog._my_data.get("clan") == null: break
			await get_tree().process_frame
		check(new_dialog._my_data.get("clan") == null, "leader left and the empty clan is gone")
	DataManager.level_option = original_levels
	DataManager.data_diamond = original_diamonds
	new_dialog.queue_free()
	AuthService._plugin_auth = null
	AuthService.is_authenticated = false
	fake.queue_free()
	await get_tree().process_frame
	print("CLAN_END_TO_END_TESTS ","PASS" if errors == 0 else "FAIL")
	get_tree().quit(0 if errors == 0 else 1)
