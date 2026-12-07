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
		DataManager.level_option.resize(5)
		DataManager.level_option[4] = false
		DataManager.data_diamond = 1000
		dialog._on_create_clan("Test Clan")
		check(not dialog._creating and not dialog._status_lbl.text.is_empty(), "creation requires fifth campaign level")
		DataManager.level_option[4] = true
		DataManager.data_diamond = 0
		dialog._on_create_clan("Test Clan")
		check(not dialog._creating, "creation requires diamonds")
		DataManager.level_option = original_levels
		DataManager.data_diamond = original_diamonds
		dialog._my_data = {"clan": {"name": "Test", "my_role": "owner"}, "members": [], "messages": [], "requests": []}
		dialog._render_in_clan()
		check(dialog._content_box.get_child_count() > 0, "clan member view renders")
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
