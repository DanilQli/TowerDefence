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
		"referral_rules":
			await _shot_referral(false)
		"referral_rules_mobile":
			await _shot_referral(true)
		"friends_screen":
			await _shot_simple("res://Scenes/UI/FriendsScreen.tscn")
		"friends_screen_mobile":
			await _shot_simple("res://Scenes/Mobile/FriendsScreen_mobile.tscn")
		"daily_tasks":
			await _shot_simple("res://Scenes/Mobile/daily_tasks_mobile.tscn")
		"daily_tasks_desktop":
			await _shot_simple("res://Scenes/SupportScenes/daily_tasks.tscn")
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
		"promo_reward":
			await _shot_promo_reward(false, 1.2)
		"promo_reward_page2":
			await _shot_promo_reward(false, 5.0)
		"promo_reward_mobile":
			await _shot_promo_reward(true, 1.2)
		"bind_dialog_login":
			await _shot_bind_dialog("login")
		"clan_members":
			await _shot_clan("members", "godot-owner", "owner-token")
		"clan_chat":
			await _shot_clan("chat", "godot-member", "member-token")
		"clan_find":
			await _shot_clan("find", "godot-guest", "guest-token")
		"clan_create":
			await _shot_clan("create", "godot-new", "new-token")
		"clan_members_donor":
			await _shot_clan("members", "godot-member", "member-token")
		"clan_members_donor_mobile":
			await _shot_clan("members", "godot-member", "member-token", true)
		"clan_members_mobile":
			await _shot_clan("members", "godot-owner", "owner-token", true)
		"clan_create_mobile":
			await _shot_clan("create", "godot-new", "new-token", true)
		"clan_chat_mobile":
			await _shot_clan("chat", "godot-owner", "owner-token", true)
		"clan_emblem_picker":
			await _shot_clan("emblem", "godot-new", "new-token")
		"clan_emblem_picker_mobile":
			await _shot_clan("emblem", "godot-new", "new-token", true)
		"bind_dialog_register":
			await _shot_bind_dialog("register")
		_:
			print("unknown shot id: ", shot_id)
	await _wait_frames(10)
	var image: Image = get_viewport().get_texture().get_image()
	image.save_png(out_path)
	print("screenshot saved to %s (size=%s)" % [out_path, str(image.get_size())])
	get_tree().quit()

## Кланы: вкладки «Участники», «Чат», «Найти», «Создать».
## Данные берутся с локального тестового сервера (PVP_SERVER), токены —
## подставные, как в ClanEndToEndTests: проверяется отрисовка, а не Firebase.
func _shot_clan(kind: String, uid: String, token: String, mobile: bool = false) -> void:
	var backdrop := ColorRect.new()
	backdrop.color = Color(0.03, 0.06, 0.09)
	backdrop.set_anchors_preset(Control.PRESET_FULL_RECT)
	add_child(backdrop)
	AuthService.current_user = {"uid": uid, "is_registered": true}
	AuthService.is_authenticated = true
	AuthService.is_guest = false
	var fake := Node.new()
	fake.set_script(load("res://Tests/FakePromoAuth.gd"))
	fake.auth = {"localid": uid, "idtoken": token}
	add_child(fake)
	AuthService._plugin_auth = fake
	var dialog := CanvasLayer.new()
	dialog.set_script(load("res://Systems/ClanDialog.gd"))
	dialog.set_meta("is_mobile", mobile)
	add_child(dialog)
	for i in 600:
		if not dialog._my_data.is_empty(): break
		await get_tree().process_frame
	match kind:
		"members":
			dialog._set_tab("members")
		"chat":
			dialog._set_tab("chat")
		"find":
			dialog._search_clans("")
			dialog._set_tab("find")
		"emblem":
			dialog._set_tab("create")
			await get_tree().process_frame
			dialog._open_emblem_picker()
			await get_tree().create_timer(0.4).timeout
		"create":
			dialog._set_tab("create")
			dialog._emblem = "crown"
			dialog._clan_type = "closed"
			dialog._region = "ru"
			dialog._render_active()
			await get_tree().process_frame
			if is_instance_valid(dialog._form_name):
				dialog._form_name.text = "Ночной дозор"
			if is_instance_valid(dialog._form_desc):
				dialog._form_desc.text = "Играем вечерами, помогаем с картами и вместе идём в рейтинг."
			if is_instance_valid(dialog._form_trophies):
				dialog._form_trophies.text = "400"
	await get_tree().create_timer(0.8).timeout


## Экран прогресса при входе/регистрации (ProgressBindDialog).
func _shot_bind_dialog(mode: String) -> void:
	var backdrop := ColorRect.new()
	backdrop.color = Color(0.06, 0.09, 0.15)
	backdrop.set_anchors_preset(Control.PRESET_FULL_RECT)
	add_child(backdrop)
	await _wait_frames(3)
	var dialog: CanvasLayer = load("res://Systems/ProgressBindDialog.gd").new()
	dialog.call("setup",
		{"levels": 14, "stars": 36, "coins": 357842, "glory": 10},
		{"levels": 9, "stars": 21, "coins": 120500, "glory": 4},
		1764000000, mode)
	add_child(dialog)
	await get_tree().create_timer(0.5).timeout


## Лента наград промокода (RewardReveal): иконки выезжают снизу, как в DBD.
## Награды собираются той же логикой, что и в диалоге промокода: каждая карта —
## отдельная карточка со своей иконкой и количеством.
func _shot_promo_reward(mobile: bool, wait: float) -> void:
	if mobile:
		_force_viewport(Vector2i(720, 1600))
	var backdrop := ColorRect.new()
	backdrop.color = Color(0.06, 0.09, 0.15)
	backdrop.set_anchors_preset(Control.PRESET_FULL_RECT)
	add_child(backdrop)
	await _wait_frames(3)
	var dialog: Node = load("res://Systems/PromoCodeDialog.gd").new()
	var cards := {}
	for i in range(1, 21):
		cards["Turret_%dT1" % i] = 20
	for i in range(1, 26):
		cards["spell_%d" % i] = 20
	var items: Array = [
		{"icon": load("res://Assets/Button/money.png"), "amount": "+5000", "caption": "Монеты", "accent": Color("ffd76a")},
		{"icon": load("res://Assets/UI/diamond.png"), "amount": "+999", "caption": "Алмазы", "accent": Color("78dcef")},
		# Скин — обычная карточка предмета: иконка скина и «Скин N».
		{"icon": dialog.call("_skin_texture", "skin:Turret_2T1:promo_star_bunny"), "amount": "+1",
			"caption": "Скин 1", "accent": Color("ffb7e6")},
	]
	items.append_array(dialog.call("_card_reward_items", cards))
	dialog.free()
	(load("res://Systems/RewardReveal.gd") as GDScript).call("show_items", items, "Промокод активирован!")
	await get_tree().create_timer(wait).timeout


func _force_viewport(size: Vector2i) -> void:
	get_window().size = size
	await get_tree().process_frame


## Панель «Вместе сильнее» в хосте на весь экран + открытый диалог заданий.
## Так же, как её показывает реальный экран друзей (панель в контейнере,
## диалог всплывает поверх).
func _shot_referral(mobile: bool) -> void:
	var backdrop := ColorRect.new()
	backdrop.color = Color(0.05, 0.08, 0.14)
	backdrop.set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
	add_child(backdrop)
	var host := Control.new()
	host.set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
	add_child(host)
	var panel := VBoxContainer.new()
	panel.set_script(load("res://Systems/ReferralPanel.gd"))
	panel.call("setup", host, mobile)
	host.add_child(panel)
	await _wait_frames(6)
	panel.call("_show_rules_dialog")
	await _wait_frames(10)


func _shot_simple(path: String) -> void:
	var backdrop := ColorRect.new()
	backdrop.color = Color(0.05, 0.08, 0.14)
	backdrop.set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
	add_child(backdrop)
	if not ResourceLoader.exists(path):
		print("missing scene: ", path)
		return
	var scene: Node = load(path).instantiate()
	add_child(scene)
	await _wait_frames(8)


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
