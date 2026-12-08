extends Node

var failures := 0
func check(ok: bool, message: String) -> void:
	if not ok:
		failures += 1
		printerr("FAIL: ", message)
	else:
		print("PASS: ", message)

func _ready() -> void:
	var menu: Control = load("res://Scenes/Mobile/Menu_mobile.tscn").instantiate()
	add_child(menu)
	for i in 5:
		await get_tree().process_frame
	var arsenal: Button = menu.get_node("%BtnNavArsenal")
	var clan: Button = menu.get_node("%BtnNavDeck")
	arsenal.pressed.emit()
	await get_tree().process_frame
	check(menu.get_node("%TabDeck").visible, "first navigation slot opens deck")
	clan.pressed.emit()
	await get_tree().process_frame
	var dialog: Node = menu.get_node_or_null("ClanDialog")
	check(dialog != null, "clan slot opens dialog")
	if dialog:
		var original_levels: Array = DataManager.level_option.duplicate()
		var original_diamonds: int = DataManager.data_diamond

		# --- состояние «не в клане»: ровно две вкладки «Найти» и «Создать» ---
		dialog._my_data = {"clan": null, "invites": []}
		dialog._render_all()
		await get_tree().process_frame
		check(dialog._tab_names == ["find", "create"], "no-clan state has find and create tabs")
		check(dialog._active_tab == "find", "find tab is default without a clan")
		var find_text: String = _texts(dialog._content_box)
		check(find_text.contains("ПОИСК"), "find tab contains the search section")
		check(not find_text.contains("ОПИСАНИЕ"), "find tab has no create form")
		check(dialog._footer_box.get_child_count() == 0, "find tab has no footer button")

		dialog._set_tab("create")
		await get_tree().process_frame
		var create_text: String = _texts(dialog._content_box)
		check(create_text.contains("НАЗВАНИЕ"), "create tab has name field")
		check(create_text.contains("СИМВОЛ"), "create tab has emblem field")
		check(create_text.contains("ОПИСАНИЕ"), "create tab has description field")
		check(create_text.contains("ТИП"), "create tab has type field")
		check(create_text.contains("ТРОФЕЕВ"), "create tab has trophies field")
		check(create_text.contains("РАСПОЛОЖЕНИЕ"), "create tab has region field")
		check(not create_text.contains("Семейный"), "create tab has no family-clan field")
		check(dialog._footer_box.get_child_count() == 1, "create tab has the create button in footer")
		check(str(dialog._footer_box.get_child(0).text).contains("100"), "create button shows the price")
		check(dialog._content_box.get_child_count() > 0, "create tab renders")

		# --- проверки при создании ---
		DataManager.level_option.resize(5)
		DataManager.level_option[4] = false
		DataManager.data_diamond = 1000
		dialog._on_create_clan("Test Clan")
		check(not dialog._creating and not dialog._status_lbl.text.is_empty(), "creation requires fifth campaign level")
		DataManager.level_option[4] = true
		DataManager.data_diamond = 0
		dialog._on_create_clan("Test Clan")
		check(not dialog._creating, "creation requires diamonds")
		dialog._on_create_clan("AB")
		check(not dialog._creating, "creation rejects short names")
		DataManager.level_option = original_levels
		DataManager.data_diamond = original_diamonds

		# --- состояние «в клане»: ровно две вкладки «Участники» и «Чат» ---
		dialog._my_data = {
			"clan": {"id": 1, "name": "Test", "my_role": "owner", "type": "closed", "emblem": "wolf",
				"description": "Наш клан", "members_count": 2, "max_members": 50, "required_trophies": 300,
				"region": "ru", "level": 2, "trophies": 640, "invite_code": "#K7M2QF9", "my_rank": 4,
				"can": {"invite": true, "approve": true, "kick": true, "promote": true, "edit": true, "rename": true, "code": true}},
			"members": [
				{"uid": "me", "nick": "Me", "role": "owner", "trophies": 320, "last_seen": 0},
				{"uid": "other", "nick": "Other", "role": "member", "trophies": 320, "last_seen": 0},
			],
			"messages": [{"id": 1, "from_uid": "other", "from_nick": "Other", "text": "привет", "ts": 0}],
			"requests": [], "join_requests": [{"uid": "guest", "nick": "Guest", "ts": 0}],
			"outgoing_invites": [], "invites": [],
		}
		dialog._render_all()
		await get_tree().process_frame
		check(dialog._tab_names == ["members", "chat"], "clan member sees members and chat tabs")
		check(dialog._active_tab == "members", "members tab is default")
		var members_text: String = _texts(dialog._content_box)
		check(members_text.contains("УЧАСТНИКИ"), "members tab lists members")
		check(members_text.contains("УРОВНИ ДОСТУПА"), "access levels legend rendered")
		check(members_text.contains("Заместитель") and members_text.contains("Старший") and members_text.contains("Наставник"), "all five ranks named")
		check(dialog._rank("owner") == 4 and dialog._rank("co_leader") == 3 and dialog._rank("veteran") == 1, "rank ladder order")
		check(dialog._can_promote("member") and dialog._can_promote("officer"), "owner promotes up to co-leader")
		check(not dialog._can_promote("co_leader"), "co-leader cannot be promoted to owner")
		check(dialog._can_kick("officer") and not dialog._can_kick("owner"), "owner kicks anyone below")
		check(members_text.contains("КОД ПРИГЛАШЕНИЯ"), "invite code block rendered")
		var code_text: String = str(dialog._my_data.get("clan", {}).get("invite_code", ""))
		check(code_text.begins_with("#") and code_text.length() == 8, "invite code looks like #XXXXXXX")
		check(dialog._can_regenerate_code(), "owner can regenerate the code")
		check(dialog._avatar_widget(3, "frame_amber", 56) != null, "chat avatar widget builds")
		check(dialog._ago_text(0) == "", "empty timestamp renders nothing")
		check(dialog._emblem_texture("wolf") != null, "clan emblem texture loads")
		check(dialog._emblem_texture("dragon").get_size().x >= 128, "emblem texture is a real image")
		for extra_key in ["bear", "lion", "tiger", "boar", "bull", "eagle", "raven", "phoenix", "serpent", "kraken",
				"helm", "wizard", "anvil", "bow", "potion", "hourglass", "compass", "volcano", "meteor", "mask"]:
			var extra_tex: Texture2D = dialog._emblem_texture(extra_key)
			check(extra_tex != null and extra_tex.get_size().x >= 128, "new emblem %s loads" % extra_key)
		dialog._open_emblem_picker()
		await get_tree().process_frame
		var picker: Node = dialog.get_node_or_null("Picker")
		check(picker != null, "emblem picker opens")
		if picker:
			check(_count_buttons(picker) >= 30, "emblem picker offers 30 icons")
			picker.queue_free()
		check(members_text.contains("ЗАЯВКИ"), "leader sees join requests")
		check(members_text.contains("Лидер"), "owner role badge shown")
		check(_texts(dialog._footer_box).contains("Покинуть клан"), "leave button lives in footer")
		check(members_text.contains("НАСТРОЙКИ"), "owner can edit clan")

		dialog._set_tab("chat")
		await get_tree().process_frame
		var chat_text: String = _texts(dialog._content_box)
		check(chat_text.contains("ЧАТ КЛАНА"), "chat tab renders messages")
		check(chat_text.contains("привет"), "chat message text visible")
		check(dialog._footer_box.get_child_count() == 1, "chat tab has the message input in footer")
		check(dialog._tab_names == ["members", "chat"], "chat tab keeps only two tabs")

		# --- вкладки переключаются обратно ---
		dialog._set_tab("members")
		await get_tree().process_frame
		check(dialog._active_tab == "members" and dialog._content_box.get_child_count() > 0, "switching tabs back works")

		dialog.queue_free()
	menu.open_tower_skins(1)
	await get_tree().process_frame
	check(menu.get_node("%TabShop/VBoxContainer/Skins").visible, "deck opens skins")
	check(not menu.get_node("%TabShop/VBoxContainer/Tabs").visible, "collection subtabs hidden")
	menu.queue_free()
	await get_tree().process_frame
	var desktop: Control = load("res://Scenes/UI/Menu.tscn").instantiate()
	add_child(desktop)
	for i in 4:
		await get_tree().process_frame
	var desktop_button: Button = desktop.get_node_or_null("CenterDock/HBoxContainer/ClanButton")
	check(desktop_button != null, "desktop clan button exists")
	if desktop_button:
		desktop_button.pressed.emit()
		await get_tree().process_frame
		check(desktop.get_node_or_null("ClanDialog") != null, "desktop opens clan dialog")
	desktop.queue_free()
	for i in 3:
		await get_tree().process_frame
	print("CLAN_UI_TESTS ", "PASS" if failures == 0 else "FAIL")
	get_tree().quit(0 if failures == 0 else 1)


func _count_buttons(node: Node) -> int:
	var total := 0
	if node is Button:
		total += 1
	for child in node.get_children():
		total += _count_buttons(child)
	return total


func _texts(node: Node) -> String:
	var out := ""
	if node is Label:
		out += (node as Label).text + "\n"
	elif node is Button:
		out += (node as Button).text + "\n"
	elif node is OptionButton:
		out += (node as OptionButton).text + "\n"
	for child in node.get_children():
		out += _texts(child)
	return out
