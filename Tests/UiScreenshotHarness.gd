extends Node

var out_path: String = "/tmp/shot.png"
var shot_id: String = "modes"

func _ready() -> void:
	var forced_locale: String = OS.get_environment("SHOT_LOCALE")
	if not forced_locale.is_empty():
		TranslationServer.set_locale(forced_locale)
	for arg in OS.get_cmdline_user_args():
		if arg.begins_with("--out="):
			out_path = arg.substr(6)
		elif arg.begins_with("--shot="):
			shot_id = arg.substr(7)
	await get_tree().process_frame
	match shot_id:
		"modes":
			await _shot_modes()
		"guide_modifiers":
			await _shot_guide()
		"duel_lobby":
			await _shot_duel_lobby()
		"duel_lobby_mobile":
			await _shot_duel_lobby_mobile()
		"guide_scroll":
			await _shot_guide_scroll()
		"skins_level":
			await _shot_skins_level()
		"skins_level_mobile":
			await _shot_skins_level_mobile()
		"game_modifiers":
			await _shot_game()
		"search_modifiers":
			await _shot_search_modifiers()
		_:
			print("unknown shot id: ", shot_id)
	await _wait_frames(10)
	var image: Image = get_viewport().get_texture().get_image()
	image.save_png(out_path)
	print("screenshot saved to %s (size=%s)" % [out_path, str(image.get_size())])
	get_tree().quit()

func _wait_frames(count: int) -> void:
	for i in range(count):
		await get_tree().process_frame

func _shot_modes() -> void:
	var backdrop := ColorRect.new()
	backdrop.color = Color(0.05, 0.08, 0.14)
	backdrop.set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
	add_child(backdrop)
	var chooser: Node = load("res://Scenes/SupportScenes/choose_game_mode.tscn").instantiate()
	add_child(chooser)
	await _wait_frames(4)

func _shot_guide() -> void:
	var guide: Node = load("res://Scenes/SupportScenes/resource_guide.tscn").instantiate()
	guide.prepare("random_modifiers")
	add_child(guide)
	await _wait_frames(6)
	guide.call_deferred("focus_section", "random_modifiers")
	await _wait_frames(10)

func _shot_duel_lobby() -> void:
	GameSession.game_mode = GameConstants.GameMode.PVP
	var lobby: Node = load("res://Scenes/SupportScenes/private_lobby.tscn").instantiate()
	add_child(lobby)
	await _wait_frames(4)
	PrivateLobby.host_lobby(DuelRules.DECK_MIRROR, true, false)
	await _wait_frames(4)
	FriendsService.friends_list = [
		{"friend_uid": "uid_alpha", "friend_nickname": "Master_Alpha", "friend_code": "#10020030"},
		{"friend_uid": "uid_beta", "friend_nickname": "Iron_Beta", "friend_code": "#10020031"},
	]
	DuelInvites.invite_friend("uid_alpha", PrivateLobby.code)
	lobby.call("_refresh")
	await _wait_frames(8)
	print("duel lobby code=", PrivateLobby.get_display_code())

func _shot_duel_lobby_mobile() -> void:
	GameSession.game_mode = GameConstants.GameMode.PVP
	var lobby: Node = load("res://Scenes/Mobile/private_lobby_mobile.tscn").instantiate()
	add_child(lobby)
	await _wait_frames(4)
	PrivateLobby.host_lobby(DuelRules.DECK_STANDARD, true, true)
	await _wait_frames(4)
	FriendsService.friends_list = [
		{"friend_uid": "uid_alpha", "friend_nickname": "Master_Alpha", "friend_code": "#10020030"},
	]
	lobby.call("_refresh")
	await _wait_frames(8)

func _shot_guide_scroll() -> void:
	var guide: Node = load("res://Scenes/SupportScenes/resource_guide.tscn").instantiate()
	guide.prepare("coins")
	add_child(guide)
	await _wait_frames(8)
	var scroll: ScrollContainer = _find_node_by_name(guide, "Scroll") as ScrollContainer
	if not is_instance_valid(scroll):
		print("guide scroll not found")
		return
	var target: Node = guide.get("section_nodes").get("spells")
	if is_instance_valid(target):
		scroll.scroll_vertical = maxi(0, int((target as Control).position.y) + 40)
	await _wait_frames(10)
	print("guide active section=", guide.get("active_section"))

func _shot_skins_level() -> void:
	var shop: Node = load("res://Scenes/SupportScenes/market_shop.tscn").instantiate()
	add_child(shop)
	await _wait_frames(4)
	shop.open_section(3)
	await _wait_frames(8)
	var skins: Node = _find_node_by_name(shop, "Skins")
	if not is_instance_valid(skins):
		print("skins tab not found")
		return
	skins.tower_picker.select(19)
	skins.tower_picker.item_selected.emit(19)
	await _wait_frames(6)
	skins._pick("skin_01")
	await _wait_frames(8)

func _shot_skins_level_mobile() -> void:
	var shop: Node = load("res://Scenes/Mobile/market_shop_mobile.tscn").instantiate()
	add_child(shop)
	await _wait_frames(4)
	shop.open_section(3)
	await _wait_frames(8)
	var skins: Node = _find_node_by_name(shop, "Skins")
	if not is_instance_valid(skins):
		print("mobile skins tab not found")
		return
	skins.tower_picker.select(19)
	skins.tower_picker.item_selected.emit(19)
	await _wait_frames(6)
	skins._pick("skin_01")
	await _wait_frames(8)

func _shot_game() -> void:
	GameSession.game_mode = GameConstants.GameMode.RANDOM_MODIFIERS
	GameSession.base_health = GameConstants.MODIFIERS_BASE_HP
	GameSession.speed_game = 0.0
	Engine.time_scale = 1.0
	var scene: Node = load("res://Scenes/UI/GameScene.tscn").instantiate()
	add_child(scene)
	await _wait_frames(60)
	await get_tree().create_timer(2.0, true, false, true).timeout
	await _wait_frames(20)
	print("mode=", GameSession.game_mode, " active=", ModifierSystem.active, " hp=", GameSession.base_health)
	var hud: Node = _find_node_by_name(self, "ModifierHud")
	var chips: Node = _find_node_by_name(self, "ModifierChips") if is_instance_valid(hud) else null
	if is_instance_valid(chips):
		print("chips visible=", chips.visible, " pos=", chips.position, " size=", chips.size, " count=", chips.get_child_count())

func _shot_search_modifiers() -> void:
	PvPSession.set_mode(MirrorDeckRules.MODE_MODIFIERS)
	var screen: Node = load("res://Scenes/SupportScenes/search_pvp.tscn").instantiate()
	add_child(screen)
	await _wait_frames(20)
	var btn: Node = screen.get_node_or_null("%BtnPlayAI")
	if is_instance_valid(btn):
		print("ai button text: ", btn.text)

func _find_node_by_name(root: Node, target: String) -> Node:
	if root.name == target:
		return root
	for child in root.get_children():
		var found: Node = _find_node_by_name(child, target)
		if is_instance_valid(found):
			return found
	return null
