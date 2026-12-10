# Tests/UiScreensTests.gd
## Экраны «О приложении» и «Общий рейтинг», плюс их кнопки в настройках и в выборе режима.
## Запуск: Tests/run_ui_screens_tests.sh
extends Node

const ABOUT_SCENE: String = "res://Scenes/Mobile/about_app_mobile.tscn"
const BOARD_SCENE: String = "res://Scenes/Mobile/leaderboard_mobile.tscn"
const SETTINGS_SCENE: String = "res://Scenes/Mobile/menu_settings_mobile.tscn"
const MODES_SCENE: String = "res://Scenes/Mobile/choose_game_mode_mobile.tscn"
const EMAIL: String = "towerdefenceapp@gmail.com"

var _failures: int = 0
var _checks: int = 0
var _host: Control


func _check(condition: bool, label: String) -> void:
	_checks += 1
	if condition:
		print("  ok: ", label)
	else:
		_failures += 1
		printerr("  FAIL: ", label)


func _wait_frames(count: int) -> void:
	for i in count:
		await get_tree().process_frame


func _text_of(node: Node) -> String:
	var out := ""
	if node is Label:
		out += (node as Label).text + " "
	if node is Button:
		out += (node as Button).text + " "
	for child in node.get_children():
		out += _text_of(child)
	return out


func _make_host() -> Control:
	var host := Control.new()
	host.name = "Host"
	host.set_anchors_preset(Control.PRESET_FULL_RECT)
	host.custom_minimum_size = Vector2(1080, 1920)
	add_child(host)
	return host


func _ready() -> void:
	# Русская локаль: интерфейс игры русскоязычный, проверяем именно его подписи.
	TranslationServer.set_locale("ru")
	await _wait_frames(2)
	_host = _make_host()
	await _test_about()
	await _test_leaderboard()
	await _test_desktop_scenes()
	await _test_friends_board_block()
	await _test_entry_points()
	await _test_logout_only_in_profile()
	await _test_private_lobby_mobile_fits()
	await _test_promo_tab_completed_label()
	await _test_leaderboard_fits_phone()
	await _test_board_real_payload()
	await _test_arsenal_badge_seen()
	await _test_promotion_details_claim_button()
	await _test_glory_claim_buttons()
	await _test_promo_cards_ready_first()
	await _test_market_and_promotion_wording()
	await _test_skin_order_shop_mastery_promo()
	await _test_leaderboard_podium()
	await _test_leaderboard_artifacts()
	await _test_mobile_achievement_levels_autoscroll()
	await _test_glory_autoscroll()
	await _test_vip_price_layout()
	_test_arsenal_badge_after_view()
	_test_task_claim_order()
	_test_medals_reorder()
	_test_deck_badge_absent()
	_test_menu_arsenal_badge()
	_test_desktop_pvp_ai_without_server()
	_test_pause_menu_in_all_modes()
	_test_shop_tab_not_remembered()
	await _test_spell_modal_close_refreshes()
	await _test_glory_scroll_desktop()
	await _test_glory_scroll_from_menu()
	await _test_desktop_achievement_levels()
	await _test_desktop_achievement_details_claim()
	await _test_desktop_achievements_grid_order()
	print("checks: %d, failures: %d" % [_checks, _failures])
	if _failures == 0:
		print("UI_SCREENS_TESTS PASS")
	else:
		printerr("UI_SCREENS_TESTS FAIL")
	get_tree().quit(0 if _failures == 0 else 1)


func _test_about() -> void:
	var scene: PackedScene = load(ABOUT_SCENE)
	_check(scene != null, "сцена «О приложении» загружается")
	if scene == null:
		return
	var about: Control = scene.instantiate()
	_host.add_child(about)
	await _wait_frames(3)

	_check(about.app_version() == "1.0.0", "версия приложения — 1.0.0")
	_check(about.email() == EMAIL, "почта для связи — %s" % EMAIL)

	var version := about.find_child("AboutVersion", true, false) as Label
	_check(version != null and version.text.contains("1.0.0"), "на экране написана версия 1.0.0")

	var email_btn := about.find_child("AboutEmail", true, false) as Button
	_check(email_btn != null and email_btn.text.contains(EMAIL), "на экране есть кнопка с почтой")

	var desc := about.find_child("AboutDesc", true, false)
	_check(desc == null, "в карточке нет рекламного описания — только название, версия и почта")

	var icon := about.find_child("AboutIcon", true, false) as TextureRect
	_check(icon != null and icon.texture != null, "на экране есть иконка приложения")

	var panel := about.find_child("Panel", true, false) as Control
	_check(panel != null and panel.size.x > 300.0 and panel.size.y > 400.0, "панель «О приложении» имеет размер")
	if panel != null:
		var view: Vector2 = get_viewport().get_visible_rect().size
		var rect := panel.get_global_rect()
		_check(rect.size.x <= view.x + 1.0 and rect.size.y <= view.y + 1.0,
			"панель «О приложении» влезает в экран (%s из %s)" % [str(rect.size), str(view)])
	about.queue_free()
	await _wait_frames(2)


func _test_leaderboard() -> void:
	var scene: PackedScene = load(BOARD_SCENE)
	_check(scene != null, "сцена «Общий рейтинг» загружается")
	if scene == null:
		return
	var board: Control = scene.instantiate()
	_host.add_child(board)
	await _wait_frames(3)

	var payload := {
		"ok": true,
		"total": 63,
		"me": {"rating": 1246, "rank": 3, "wins": 12, "losses": 5, "games": 17},
		"top": [
			{"id": "u_9", "nick": "DragonSlayer", "rating": 1584, "wins": 21, "losses": 6, "games": 27},
			{"id": "u_3", "nick": "NightOwl", "rating": 1402, "wins": 18, "losses": 9, "games": 27},
			{"id": "u_4", "nick": "МояНик", "rating": 1246, "wins": 12, "losses": 5, "games": 17},
			{"id": "u_5", "nick": "Руна", "rating": 1080, "wins": 6, "losses": 7, "games": 13},
			{"id": "u_6", "nick": "ArcherX", "rating": 1012, "wins": 4, "losses": 5, "games": 9},
		],
	}
	board.call("_fill", payload)
	await _wait_frames(2)

	var list := board.find_child("List", true, false) as VBoxContainer
	_check(list != null and list.get_child_count() == 5, "в списке рейтинга столько строк, сколько пришло (5)")

	var own_rating := board.find_child("OwnRating", true, false) as Label
	_check(own_rating != null and own_rating.text == "1246", "свой рейтинг показан отдельной карточкой")

	var own_rank := board.find_child("OwnRank", true, false) as Label
	_check(own_rank != null and not own_rank.text.contains("#")
		and own_rank.text.contains("3") and own_rank.text.contains("63"),
		"своё место показано как «3 из 63», без решётки")

	var own_stats := board.find_child("OwnStats", true, false) as Label
	_check(own_stats != null and own_stats.text.contains("12") and own_stats.text.contains("71"),
		"в своей карточке есть победы и процент побед")
	_check(own_stats != null and not own_stats.text.contains("уровень"),
		"в своей карточке нет уровня игрока (его не существует)")

	if list != null and list.get_child_count() == 5:
		var first := list.get_child(0) as Control
		var first_place := first.find_child("*", true, false)
		var place_text := _text_of(first)
		var place_badge := first.find_child("Place_1", true, false) as Control
		_check(place_text.contains("1") and place_badge != null,
			"первое место подписано и с медальным бейджем")
		_check(first_place != null, "строка рейтинга собрана из узлов")

		var me_row := list.get_child(2) as Control
		var me_text := _text_of(me_row)
		_check(me_text.contains("вы") or me_text.contains("you"), "своя строка в списке помечена «вы»")
		_check(int(me_row.get_meta("rank", 0)) == 3, "у своей строки правильный номер места")

	board.call("_fill", {"ok": true, "total": 0, "me": {"rating": 1000, "rank": 0}, "top": []})
	await _wait_frames(2)
	var status := board.find_child("BoardStatus", true, false) as Label
	_check(status != null and status.text.length() > 0, "пустой рейтинг показывает понятный статус")
	board.queue_free()
	await _wait_frames(2)

	# Открытие с уже полученным рейтингом: список заполняется сразу, без ожидания сети.
	FriendsService.global_board = payload
	FriendsService.global_board_at = Time.get_ticks_msec()
	var cached: Control = scene.instantiate()
	_host.add_child(cached)
	await _wait_frames(3)
	var cached_list := cached.find_child("List", true, false) as VBoxContainer
	_check(cached_list != null and cached_list.get_child_count() == 5,
		"рейтинг из кэша показывается сразу при открытии")
	_check(not bool(cached.get("_pending")), "свежий кэш не запускает повторный запрос к серверу")
	cached.queue_free()
	FriendsService.global_board = {}
	FriendsService.global_board_at = 0
	await _wait_frames(2)


func _test_desktop_scenes() -> void:
	var about: PackedScene = load("res://Scenes/UI/AboutApp.tscn")
	_check(about != null, "десктопная сцена «О приложении» загружается")
	if about != null:
		var node: Control = about.instantiate()
		_host.add_child(node)
		await _wait_frames(3)
		var version := node.find_child("AboutVersion", true, false) as Label
		_check(version != null and version.text.contains("1.0.0"), "на десктопе тоже видна версия 1.0.0")
		node.queue_free()
		await _wait_frames(2)

	var board: PackedScene = load("res://Scenes/UI/Leaderboard.tscn")
	_check(board != null, "десктопная сцена «Рейтинг» загружается")
	if board != null:
		var node2: Control = board.instantiate()
		_host.add_child(node2)
		await _wait_frames(3)
		node2.call("_fill", {
			"ok": true, "total": 20,
			"me": {"rating": 1246, "rank": 1, "wins": 3, "losses": 1, "games": 4},
			"top": [{"nick": "Desktop", "rating": 1246, "wins": 3, "games": 4}],
		})
		await _wait_frames(2)
		var list := node2.find_child("List", true, false) as VBoxContainer
		_check(list != null and list.get_child_count() == 1, "на десктопе список рейтинга заполняется")
		var own := node2.find_child("OwnStats", true, false) as Label
		_check(own != null and own.text.contains("побед") and not own.text.contains("уровень"),
			"в своей карточке только победы/поражения, без выдуманного уровня")
		var own_rank := node2.find_child("OwnRank", true, false) as Label
		_check(own_rank != null and not own_rank.text.contains("#"),
			"в месте игрока нет решётки («1 из 20»)")
		_check(node2.find_child("Level_1", true, false) == null,
			"в строке рейтинга нет уровня")
		node2.queue_free()
		await _wait_frames(2)


func _test_friends_board_block() -> void:
	for path in ["res://Scenes/Mobile/FriendsScreen_mobile.tscn", "res://Scenes/UI/FriendsScreen.tscn"]:
		var scene: PackedScene = load(path)
		_check(scene != null, "экран друзей загружается: %s" % path.get_file())
		if scene == null:
			continue
		var screen: Control = scene.instantiate()
		_host.add_child(screen)
		await _wait_frames(4)
		var card := screen.find_child("PvpBoardCard", true, false) as Control
		_check(card != null, "в табе «Рейтинг» есть карточка общего рейтинга (%s)" % path.get_file())
		var label := screen.find_child("PvpBoardLabel", true, false) as Label
		var button := screen.find_child("PvpBoardButton", true, false) as Button
		_check(label != null, "в карточке есть строка со своим местом (%s)" % path.get_file())
		_check(button != null and button.text.contains("🏆"), "есть кнопка «Весь рейтинг» (%s)" % path.get_file())
		if label != null:
			screen.call("_on_pvp_board_received", {
				"ok": true, "total": 63,
				"me": {"rating": 1246, "rank": 3, "wins": 12, "losses": 5, "games": 17, "level": 14},
				"top": [],
			})
			await _wait_frames(2)
			_check(label.text.contains("3") and label.text.contains("63") and label.text.contains("1246")
				and not label.text.contains("#") and not label.text.contains("уровень"),
				"карточка показывает место, число игроков и очки (%s)" % path.get_file())
		# Окно «Весь рейтинг» должно быть ПОВЕРХ панели друзей (z_index 85).
		screen.call("_on_pvp_board_pressed")
		await _wait_frames(3)
		var overlay := get_tree().current_scene.find_child("Leaderboard", true, false) as Control
		_check(overlay != null, "окно «Весь рейтинг» открывается из экрана друзей (%s)" % path.get_file())
		if overlay != null:
			_check(overlay.z_index > screen.z_index,
				"окно рейтинга выше панели друзей (z %d > %d)" % [overlay.z_index, screen.z_index])
			overlay.queue_free()
			await _wait_frames(2)
		screen.queue_free()
		await _wait_frames(3)


func _test_entry_points() -> void:
	var modes: PackedScene = load(MODES_SCENE)
	if modes != null:
		var screen := modes.instantiate()
		_host.add_child(screen)
		await _wait_frames(2)
		var rating_btn := screen.find_child("ButtonRating", true, false) as Button
		_check(rating_btn != null, "на экране выбора режима есть кнопка рейтинга")
		_check(rating_btn != null and rating_btn.text.to_lower().contains("рейтинг"), "кнопка рейтинга подписана")
		screen.queue_free()
		await _wait_frames(2)

	var menu_scene: PackedScene = load("res://Scenes/UI/Menu.tscn")
	if menu_scene != null:
		var menu := menu_scene.instantiate()
		_host.add_child(menu)
		await _wait_frames(3)
		var rating_icon := menu.find_child("ButtonRating", true, false) as Button
		_check(rating_icon == null, "кнопки рейтинга в верхней панели меню больше нет")
		var friends_btn := menu.find_child("ButtonFriendsIcon", true, false) as Button
		var task_btn := menu.find_child("ButtonTask", true, false) as Button
		_check(friends_btn != null and task_btn != null,
			"остальные кнопки верхней панели на месте")
		menu.queue_free()
		await _wait_frames(2)

	var desktop_settings: PackedScene = load("res://Scenes/UI/MenuSettings.tscn")
	if desktop_settings != null:
		var ds := desktop_settings.instantiate()
		_host.add_child(ds)
		await _wait_frames(3)
		var about_ds := ds.find_child("ButtonAbout", true, false) as Button
		_check(about_ds != null and about_ds.text.length() > 0, "в десктопных настройках есть «О приложении»")
		ds.queue_free()
		await _wait_frames(2)

	var settings: PackedScene = load(SETTINGS_SCENE)
	if settings != null:
		var panel := settings.instantiate()
		_host.add_child(panel)
		await _wait_frames(2)
		var about_btn := panel.find_child("BtnAbout", true, false) as Button
		_check(about_btn != null, "в настройках есть кнопка «О приложении»")
		_check(about_btn != null and about_btn.text.to_lower().contains("приложении"),
			"кнопка в настройках подписана «О приложении»")
		panel.queue_free()
		await _wait_frames(2)


## Выход должен быть ровно в одном месте — в профиле (и в настройках).
## Кнопка «Выйти» в шапке главного экрана удалена как устаревший способ.
func _test_logout_only_in_profile() -> void:
	var menu_scene: PackedScene = load("res://Scenes/UI/Menu.tscn")
	if menu_scene != null:
		var menu := menu_scene.instantiate()
		_host.add_child(menu)
		await _wait_frames(3)
		_check(menu.find_child("ButtonLogoutIcon", true, false) == null,
			"в шапке главного экрана больше нет кнопки выхода")
		_check(menu.find_child("ButtonProfileIcon", true, false) != null,
			"кнопка профиля в шапке осталась")
		menu.queue_free()
		await _wait_frames(2)

	for path in ["res://Scenes/Mobile/ProfileScreen_mobile.tscn", "res://Scenes/UI/ProfileScreen.tscn"]:
		var scene: PackedScene = load(path)
		if scene == null:
			_check(false, "экран профиля загружается: %s" % path.get_file())
			continue
		var screen := scene.instantiate()
		_host.add_child(screen)
		await _wait_frames(3)
		var has_logout := false
		for node in screen.find_children("*", "Button", true, false):
			var text: String = (node as Button).text.to_lower()
			if text.contains("выйти") or text.contains("log out"):
				has_logout = true
				break
		_check(has_logout, "в профиле есть кнопка выхода (%s)" % path.get_file())
		screen.queue_free()
		await _wait_frames(2)


## Лобби дружеской дуэли на телефоне раньше было шире экрана (760 × ui_scale)
## и выглядело растянутым. Теперь панель подстраивается под экран.
func _test_private_lobby_mobile_fits() -> void:
	var scene: PackedScene = load("res://Scenes/Mobile/private_lobby_mobile.tscn")
	_check(scene != null, "мобильное лобби дуэли загружается")
	if scene == null:
		return
	# Узкий «телефонный» контейнер: 500 единиц ширины.
	var phone := Control.new()
	phone.name = "PhoneFrame"
	phone.custom_minimum_size = Vector2(500, 900)
	phone.size = Vector2(500, 900)
	_host.add_child(phone)
	await _wait_frames(1)

	var screen := scene.instantiate()
	phone.add_child(screen)
	await _wait_frames(3)

	var panel := screen.find_child("LobbyPanel", true, false) as Control
	_check(panel != null, "в мобильном лобби есть панель")
	if panel != null:
		_check(panel.size.x <= phone.size.x + 1.0,
			"панель лобби не шире экрана (%d ≤ %d)" % [int(panel.size.x), int(phone.size.x)])
	var scroll := screen.find_child("LobbyScroll", true, false)
	_check(scroll != null, "содержимое мобильного лобби прокручивается")

	screen.queue_free()
	phone.queue_free()
	await _wait_frames(2)


## На телефоне под заголовком «Достижения» должна быть строка
## «Достижений выполнены: n / m» — раньше её не было вовсе.
func _test_promo_tab_completed_label() -> void:
	var scene: PackedScene = load("res://Scenes/Mobile/promo_tab.tscn")
	_check(scene != null, "вкладка «Достижения» загружается")
	if scene == null:
		return
	var tab := scene.instantiate()
	_host.add_child(tab)
	await _wait_frames(3)
	var label := tab.find_child("AchievementsCompleted", true, false) as Label
	_check(label != null, "на вкладке есть счётчик выполненных достижений")
	if label != null:
		_check(label.text.contains("/") and label.text.length() > 5,
			"счётчик показывает «n / m» (%s)" % label.text)
		_check(label.is_visible_in_tree(), "счётчик не скрыт панелью")
	tab.queue_free()
	await _wait_frames(2)



## Арсенал: индикатор «есть что улучшить/купить» не зависит от денег и гаснет
## после того, как игрок открыл подробности башни.
func _test_arsenal_badge_seen() -> void:
	print("[arsenal]")
	var unowned := {"have": false, "level": 0, "cards": 0, "ability": [false, false, false]}
	var upgraded := {"have": true, "level": 2, "cards": 0, "ability": [false, false, false]}
	var money_before := int(DataManager.data_money)
	DataManager.data_money = 0
	BadgeSeen.clear()
	_check(NotificationBadges.tower_badge_count(0, unowned) > 0,
		"индикатор башни виден даже без денег")
	BadgeSeen.mark_tower_seen(0, unowned)
	_check(NotificationBadges.tower_badge_count(0, unowned) == 0,
		"после просмотра подробностей башни индикатор гаснет")
	_check(NotificationBadges.tower_badge_count(0, upgraded) > 0,
		"новая возможность снова поднимает индикатор")
	BadgeSeen.mark_tower_seen(0, upgraded)
	_check(NotificationBadges.tower_badge_count(0, upgraded) == 0,
		"повторный просмотр снова гасит индикатор")
	DataManager.data_money = money_before
	BadgeSeen.clear()


## В окне подробностей достижения у награды, которую можно забрать, должна быть
## кнопка «Забрать», а не только жёлтая подсветка карточки.
func _test_promotion_details_claim_button() -> void:
	print("[promotion details]")
	var scene: PackedScene = load("res://Scenes/Mobile/details_promotion_mobile.tscn")
	if scene == null:
		_check(false, "окно подробностей достижения загружается")
		return
	var prev_levels: Array = DataManager.promotion_progress_level.duplicate(true)
	var prev_end: Array = DataManager.promotion_progress_level_data_end.duplicate(true)
	# Первый уровень первой медали пройден, но награда не забрана.
	DataManager.promotion_progress_level[0] = 1
	DataManager.promotion_progress_level_data_end[0][0] = ""
	DataManager.promotion_progress_level_data_end[0][1] = "claimed"

	var modal: Control = scene.instantiate()
	_host.add_child(modal)
	await _wait_frames(2)
	if modal.has_method("setup"):
		modal.setup(0)
	await _wait_frames(3)

	var claim := modal.find_child("ClaimRewardButton", true, false) as Button
	_check(claim != null, "у доступной награды есть кнопка «Забрать»")
	if claim != null:
		_check(claim.is_visible_in_tree(), "кнопка «Забрать» видна")
		_check(claim.text.to_lower().contains("забрать") or claim.text.to_lower().contains("claim"),
			"на кнопке написано «Забрать» (%s)" % claim.text)
		_check(claim.mouse_filter == Control.MOUSE_FILTER_STOP or claim.mouse_filter == Control.MOUSE_FILTER_PASS,
			"кнопка «Забрать» нажимается")
		var card: Control = claim.get_parent().get_parent() as Control
		if is_instance_valid(card):
			var claim_rect: Rect2 = claim.get_global_rect()
			var card_rect: Rect2 = card.get_global_rect()
			_check(claim_rect.position.y >= card_rect.position.y - 1.0 and claim_rect.end.y <= card_rect.end.y + 1.0,
				"кнопка «Забрать» целиком внутри карточки награды")

	modal.queue_free()
	DataManager.promotion_progress_level = prev_levels
	DataManager.promotion_progress_level_data_end = prev_end
	await _wait_frames(2)


## Путь славы: у награды, которую можно получить, есть кнопка «Забрать».
func _test_glory_claim_buttons() -> void:
	print("[glory]")
	var scene: PackedScene = load("res://Scenes/Mobile/glory_tab.tscn")
	if scene == null:
		_check(false, "вкладка «Путь славы» загружается")
		return
	var prev_level := int(DataManager.glory_level)
	var prev_state: Array = DataManager.glory_rewards_level_get.duplicate(true)
	DataManager.glory_level = 3
	DataManager.glory_rewards_level_get = [[0, 0], [0, 0], [0, 0]]

	var tab: Control = scene.instantiate()
	_host.add_child(tab)
	await _wait_frames(4)
	var claims := tab.find_children("FreeClaim", "Button", true, false)
	_check(claims.size() > 0, "у награды Пути славы есть кнопка «Забрать»")
	var visible_claim: Button = null
	for node in claims:
		if (node as Button).is_visible_in_tree():
			visible_claim = node as Button
			break
	_check(visible_claim != null, "кнопка «Забрать» видна у доступной награды")
	if visible_claim != null:
		_check(visible_claim.text.to_lower().contains("забрать") or visible_claim.text.to_lower().contains("claim"),
			"на кнопке Пути славы написано «Забрать» (%s)" % visible_claim.text)
	tab.queue_free()
	DataManager.glory_level = prev_level
	DataManager.glory_rewards_level_get = prev_state
	await _wait_frames(2)


## Сетка достижений: медаль с неполученной наградой переезжает в начало сетки,
## после получения возвращается на своё место.
func _test_promo_cards_ready_first() -> void:
	print("[promo grid]")
	var scene: PackedScene = load("res://Scenes/Mobile/promo_tab.tscn")
	if scene == null:
		_check(false, "вкладка «Достижения» загружается")
		return
	var prev_levels: Array = DataManager.promotion_progress_level.duplicate(true)
	var prev_end: Array = DataManager.promotion_progress_level_data_end.duplicate(true)
	var prev_progress: Array = DataManager.promotion_progress.duplicate(true)
	for i in range(DataManager.promotion_progress_level.size()):
		DataManager.promotion_progress_level[i] = 0
		if i < DataManager.promotion_progress.size():
			DataManager.promotion_progress[i] = 0
		for k in range(DataManager.promotion_progress_level_data_end[i].size()):
			DataManager.promotion_progress_level_data_end[i][k] = ""
	# Готова к получению третья медаль.
	DataManager.promotion_progress_level[2] = 1
	DataManager.promotion_progress_level_data_end[2][0] = ""

	var tab: Control = scene.instantiate()
	_host.add_child(tab)
	await _wait_frames(4)
	var flow := tab.find_child("HFlowContainer", true, false) as Control
	_check(flow != null, "сетка достижений на месте")
	if flow != null and flow.get_child_count() > 0:
		var first := flow.get_child(0)
		var bound: Variant = first.get("_bound_id")
		_check(int(bound) == 2 if bound != null else false,
			"медаль с готовой наградой поднялась в начало сетки (первая — %s)" % str(bound))
	if flow != null:
		# Награду забрали — медаль возвращается на своё место (id 2 → третья).
		DataManager.promotion_progress_level_data_end[2][0] = "claimed"
		if tab.has_method("_update_ui"):
			tab._update_ui()
		await _wait_frames(3)
		if flow.get_child_count() > 2:
			var bound_after: Variant = flow.get_child(2).get("_bound_id")
			_check(int(bound_after) == 2 if bound_after != null else false,
				"после получения медаль вернулась на своё место (третья — %s)" % str(bound_after))
	tab.queue_free()
	DataManager.promotion_progress_level = prev_levels
	DataManager.promotion_progress_level_data_end = prev_end
	if DataManager.promotion_progress.size() == prev_progress.size():
		DataManager.promotion_progress = prev_progress
	await _wait_frames(2)



## Магазин: у забранного бесплатного подарка надпись «ПОЛУЧЕНО», а не
## «РАСПРОДАНО». Пороги первых достижений растут от уровня к уровню.
## Порядок скинов на вкладке: магазинные → за мастерство → остальные способы
## получения (промо и т.п.) в самом конце. Промо-скин «зайка» больше не
## вклинивается в середину списка.
func _test_skin_order_shop_mastery_promo() -> void:
	print("[skin order]")
	var tab: Control = load("res://Scenes/Mobile/shop_skins_tab_mobile.gd").new()
	tab.embedded_in_market = false
	_host.add_child(tab)
	await _wait_frames(3)
	var ids: Array[String] = []
	for card in tab.cards.get_children():
		ids.append(str(card.get_meta("skin_id", "")))
	_check(not ids.is_empty(), "во вкладке скинов есть карточки (%d)" % ids.size())
	# Ракета (Turret_2T1) — у неё три магазинных скина и промо-скин.
	tab.tower_picker.select(1)
	tab.call("_on_tower_selected", 1)
	await _wait_frames(3)
	DataManager.data["Skins"]["owned"]["Turret_2T1"] = ["promo_star_bunny", "xp1"]
	tab.call("_refresh")
	await _wait_frames(3)
	ids.clear()
	for card in tab.cards.get_children():
		ids.append(str(card.get_meta("skin_id", "")))
	var pos := func(sid: String) -> int: return ids.find(sid)
	_check(pos.call("default") == 0, "первым идёт базовый облик")
	_check(pos.call("skin_01") > 0 and pos.call("skin_03") > 0, "магазинные скины есть в списке")
	_check(pos.call("xp1") > pos.call("skin_03"), "скины за мастерство идут после магазинных")
	_check(pos.call("promo_star_bunny") == ids.size() - 1,
		"промо-скин зайки — последний в списке (%s)" % str(ids))
	DataManager.data["Skins"]["owned"]["Turret_2T1"] = []
	tab.queue_free()
	await _wait_frames(2)


func _test_market_and_promotion_wording() -> void:
	print("[market]")
	var sold_out := tr("KEY_SHOP_SOLD_OUT").to_lower()
	_check(sold_out.contains("получ") or sold_out.contains("received"),
		"у забранного подарка надпись «ПОЛУЧЕНО» (%s)" % tr("KEY_SHOP_SOLD_OUT"))
	_check(not sold_out.contains("распродан") and not sold_out.contains("sold out"),
		"надписи «РАСПРОДАНО» больше нет")
	var thresholds_ok := true
	for row in GameConstants.NUMBER_LEVEL_PROMOTION:
		for k in range(1, (row as Array).size()):
			if int((row as Array)[k]) <= int((row as Array)[k - 1]):
				thresholds_ok = false
	_check(thresholds_ok, "пороги уровней достижений растут монотонно")

## Общий рейтинг: подиум первых трёх мест с короной у лидера, подсказка
## «сколько очков до следующего места» и компактный чип побед на телефоне.
func _test_leaderboard_podium() -> void:
	print("[leaderboard podium]")
	var scene: PackedScene = load(BOARD_SCENE)
	if scene == null:
		_check(false, "сцена рейтинга загружается")
		return
	var phone := Control.new()
	phone.size = Vector2(460, 900)
	_host.add_child(phone)
	await _wait_frames(1)
	var board := scene.instantiate()
	phone.add_child(board)
	await _wait_frames(3)
	board.call("_fill", {
		"total": 5,
		"me": {"rating": 1210, "rank": 2, "wins": 9, "losses": 4, "games": 13},
		"top": [
			{"nick": "Лидер", "rating": 1300, "wins": 12, "losses": 2, "games": 14},
			{"nick": "Я", "rating": 1210, "wins": 9, "losses": 4, "games": 13},
			{"nick": "Третий", "rating": 1100, "wins": 7, "losses": 6, "games": 13},
			{"nick": "Четвёртый", "rating": 1000, "wins": 5, "losses": 8, "games": 13},
			{"nick": "Пятый", "rating": 900, "wins": 3, "losses": 9, "games": 12},
		],
	})
	await _wait_frames(3)

	var podium := board.find_child("Podium", true, false) as Control
	_check(podium != null and podium.is_visible_in_tree(), "на экране есть подиум первых мест")
	if podium != null:
		_check(podium.get_child_count() == 3, "на подиуме три первых места")
		var leader := podium.find_child("Podium_1", true, false) as Control
		_check(leader != null, "карточка лидера на подиуме")
		if leader != null:
			_check(leader.find_child("Crown", true, false) != null, "у лидера нарисована корона")
			var leader_text := _text_of(leader)
			_check(leader_text.contains("1300"), "на карточке лидера видны его очки")
		var order_ok := false
		if podium.get_child_count() == 3:
			order_ok = (podium.get_child(1) as Node).name == "Podium_1"
		_check(order_ok, "лидер стоит в центре подиума, второе место слева")

	var hint := board.find_child("OwnHint", true, false) as Label
	_check(hint != null and hint.is_visible_in_tree(), "видна подсказка про следующее место")
	if hint != null:
		_check(hint.text.contains("90") or hint.text.contains("1300"),
			"подсказка считает, сколько очков не хватает (%s)" % hint.text)

	var table_caption := board.find_child("TableCaption", true, false) as Label
	_check(table_caption != null and table_caption.text.length() > 0,
		"у таблицы есть заголовок")
	var close_button := board.find_child("BtnCloseBoard", true, false) as Button
	var bottom_refresh := board.find_child("BtnRefresh", true, false) as Button
	_check(close_button != null and bottom_refresh != null, "в шапке крестик, обновление — отдельной кнопкой")
	if close_button != null:
		_check(close_button.text == "✕", "используется штатная кнопка закрытия игры, а не самодельная (%s)" % close_button.text)
	# Заголовок и подпись не должны заезжать под кнопку закрытия.
	var title_label := board.find_child("BoardTitle", true, false) as Label
	var subtitle_label := board.find_child("BoardSubtitle", true, false) as Label
	if title_label != null and subtitle_label != null and close_button != null:
		var close_left: float = close_button.get_global_rect().position.x
		_check(title_label.get_global_rect().end.x <= close_left + 1.0,
			"заголовок не заходит под крестик (%d ≤ %d)"
				% [int(title_label.get_global_rect().end.x), int(close_left)])
		_check(subtitle_label.get_global_rect().end.x <= close_left + 1.0,
			"подпись не заходит под крестик (%d ≤ %d)"
				% [int(subtitle_label.get_global_rect().end.x), int(close_left)])
		_check(title_label.text.length() > 4, "заголовок виден целиком или с многоточием (%s)" % title_label.text)
	if close_button != null:
		_check(close_button.custom_minimum_size.x >= 56.0,
			"кнопка закрытия не меньше комфортной зоны касания")
		_check(close_button.custom_minimum_size.x <= 64.0,
			"крестик компактный, а не на пол-шапки (%d px)" % int(close_button.custom_minimum_size.x))

	var list := board.find_child("List", true, false) as Control
	_check(list != null and list.get_child_count() == 5, "таблица показывает все пришедшие строки")
	if list != null and list.get_child_count() > 0:
		var first_text := _text_of(list.get_child(0))
		_check(first_text.contains("Лидер"), "строка лидера подписана его ником")
		_check(list.find_child("WinChip", true, false) != null,
			"на телефоне вместо колонки побед — чип с процентом побед")

	board.queue_free()
	phone.queue_free()
	await _wait_frames(2)


## Панель рейтинга не должна быть шире экрана: раньше размер считался по
## пикселям вьюпорта, и на телефоне панель обрезалась справа.
func _test_leaderboard_fits_phone() -> void:
	var scene: PackedScene = load(BOARD_SCENE)
	if scene == null:
		_check(false, "сцена рейтинга загружается")
		return
	var phone := Control.new()
	phone.name = "PhoneFrameBoard"
	phone.size = Vector2(460, 900)
	_host.add_child(phone)
	await _wait_frames(1)

	var board := scene.instantiate()
	phone.add_child(board)
	await _wait_frames(3)
	board.call("_fill", {
		"total": 2,
		"me": {"rating": 1200, "rank": 1, "wins": 1, "losses": 0, "games": 1, "level": 1},
		"top": [
			{"id": "u_1", "nick": "Чаонтан", "rating": 1200, "wins": 1, "level": 1},
			{"id": "u_2", "nick": "Данэ М", "rating": 1000, "wins": 0, "level": 1},
		],
	})
	await _wait_frames(2)

	var panel := board.find_child("Panel", true, false) as Control
	_check(panel != null, "панель рейтинга найдена")
	if panel != null:
		_check(panel.size.x <= phone.size.x + 1.0,
			"панель рейтинга не шире экрана (%d ≤ %d)" % [int(panel.size.x), int(phone.size.x)])
		_check(panel.position.x >= -1.0 and panel.position.x + panel.size.x <= phone.size.x + 1.0,
			"панель рейтинга не выходит за края экрана")
	var own_stats := board.find_child("OwnStats", true, false) as Label
	_check(own_stats != null and own_stats.text.contains("1"),
		"в своей карточке видна статистика (%s)" % (own_stats.text if own_stats else "—"))
	var spinner := board.find_child("LoadingSpinner", true, false) as Control
	_check(spinner != null, "у окна рейтинга есть кружок загрузки")

	# Баг кнопки «Обновить»: подпись «обновляю…» с автопереносом получала
	# нулевую ширину, писалась по одной букве в столбик и выдавливала список.
	board.call("request_refresh")
	await _wait_frames(1)
	# Тот же вид, что на телефоне во время загрузки: «обновляю…» + кружок.
	board.call("_set_status", "обновляю…", false, true)
	await _wait_frames(2)
	var status := board.find_child("BoardStatus", true, false) as Label
	_check(status != null and status.size.x > 60.0,
		"подпись «обновляю…» в строку, а не столбиком (%d px)" % int(status.size.x) if status else "нет статуса")
	if status != null:
		_check(status.get_line_count() == 1, "подпись статуса — одна строка")
	var status_row := board.find_child("StatusRow", true, false) as Control
	if status_row != null:
		_check(status_row.size.y <= 160.0,
			"строка статуса не раздувается (%d px)" % int(status_row.size.y))
	var scroll_after := board.find_child("Scroll", true, false) as Control
	_check(scroll_after != null and scroll_after.size.y >= panel.size.y * 0.4,
		"список не схлопывается во время обновления (%d px)" % int(scroll_after.size.y if scroll_after else 0))
	# Строки не должны вылезать за панель: на телефоне так обрезались рейтинг и победы.
	var list := board.find_child("List", true, false) as Control
	if list != null and panel != null and list.get_child_count() > 0:
		var row := list.get_child(0) as Control
		_check(row.size.x <= panel.size.x + 1.0,
			"строка рейтинга не шире панели (%d ≤ %d)" % [int(row.size.x), int(panel.size.x)])
		_check(list.find_child("Wins_1", true, false) == null,
			"на узком экране колонка «побед» скрыта")
		var scroll_box := list.get_parent().get_parent() as Control
		_check(scroll_box != null and scroll_box.size.y >= panel.size.y * 0.4,
			"списку рейтинга достаётся заметная часть окна (%d из %d)"
				% [int(scroll_box.size.y) if scroll_box else 0, int(panel.size.y)])
	board.queue_free()
	phone.queue_free()
	await _wait_frames(2)


## Реальные карточки из Firebase (с рамкой, титулом и аватаром) должны
## превращаться в видимые строки — раньше на телефоне список оставался пустым.
func _test_board_real_payload() -> void:
	var scene: PackedScene = load(BOARD_SCENE)
	if scene == null:
		_check(false, "сцена рейтинга загружается")
		return
	var phone := Control.new()
	phone.size = Vector2(460, 900)
	_host.add_child(phone)
	await _wait_frames(1)
	var board := scene.instantiate()
	phone.add_child(board)
	await _wait_frames(3)
	board.call("_fill", {
		"total": 2,
		"source": "firebase",
		"me": {"rating": 1200, "rank": 1, "wins": 1, "losses": 0, "games": 1},
		"top": [
			{"id": "uid_a", "nick": "Данэ М", "avatar_id": 1, "cosmetic_frame": "frame_default",
				"cosmetic_title": "title_recruit", "rating": 1200, "wins": 1, "online": false},
			{"id": "uid_b", "nick": "Чаонтан", "avatar_id": 3, "cosmetic_frame": "frame_gold",
				"cosmetic_title": "", "rating": 1000, "wins": 0, "online": false},
		],
	})
	await _wait_frames(3)
	var list := board.find_child("List", true, false) as VBoxContainer
	_check(list != null and list.get_child_count() == 2, "карточки игроков превращаются в две строки")
	var panel := board.find_child("Panel", true, false) as Control
	if list != null and panel != null:
		for child in list.get_children():
			_check((child as Control).size.x <= panel.size.x + 1.0,
				"строка с рамкой и титулом не шире панели")
	_check(board.find_child("Level_1", true, false) == null, "в строке нет уровня игрока")
	board.queue_free()
	phone.queue_free()
	await _wait_frames(2)


## Артефакты экрана рейтинга со скриншота: обрезанные подписи колонок, «···» на
## плашке места, обрезанная карточка лидера, схлопнутые очки своей карточки и
## шов в кружке с местом.
func _test_leaderboard_artifacts() -> void:
	print("[leaderboard artifacts]")
	var scene: PackedScene = load(BOARD_SCENE)
	if scene == null:
		_check(false, "сцена рейтинга загружается")
		return
	var host := Control.new()
	host.size = Vector2(1040, 700)
	_host.add_child(host)
	await _wait_frames(1)
	var board := scene.instantiate()
	host.add_child(board)
	await _wait_frames(3)
	board.call("_fill", {
		"total": 3,
		"me": {"rating": 1000, "rank": 1, "wins": 1, "losses": 0, "games": 1},
		"top": [
			{"nick": "Чемпион", "rating": 1200, "wins": 3, "losses": 1, "games": 4},
			{"nick": "Данэ М", "rating": 1000, "wins": 1, "losses": 0, "games": 1},
			{"nick": "Dark", "rating": 0, "wins": 0, "losses": 0, "games": 0},
		],
	})
	await _wait_frames(4)

	# 1. Подписи колонок «ПОБЕДЫ»/«ОЧКИ» больше не режутся.
	for caption_name in ["TableWinsCaption", "TablePointsCaption"]:
		var caption := board.find_child(caption_name, true, false) as Label
		if caption == null:
			_check(false, "подпись колонки %s найдена" % caption_name)
			continue
		_check(_label_fits(caption), "подпись «%s» видна целиком (%d ≥ %d)"
			% [caption.text, int(caption.size.x), int(_label_text_width(caption))])

	# 2. Плашки мест не сжимаются в «···» и карточка лидера не обрезана.
	var podium := board.find_child("Podium", true, false) as Control
	if podium != null:
		for place in [1, 2, 3]:
			var plate := board.find_child("PodiumPlace_%d" % place, true, false) as Label
			if plate == null:
				_check(false, "плашка места %d найдена" % place)
				continue
			_check(_label_fits(plate) and not plate.text.contains("\u2026"),
				"плашка места %d подписана («%s»)" % [place, plate.text])
		var leader := podium.find_child("Podium_1", true, false) as Control
		if leader != null:
			_check(podium.size.y >= 240.0,
				"подиум выше карточки лидера, низ не срезан (%d px)" % int(podium.size.y))
			_check(leader.get_global_rect().end.y <= podium.get_global_rect().end.y + 1.0,
				"карточка лидера целиком внутри подиума")

	# 3. Очки в своей карточке видны (раньше колонка схлопывалась в ноль).
	var own_rating := board.find_child("OwnRating", true, false) as Label
	if own_rating == null:
		_check(false, "очки своей карточки найдены")
	else:
		_check(own_rating.text == "1000", "в своей карточке видны очки (%s)" % own_rating.text)
		_check(_label_fits(own_rating) and own_rating.size.x > 20.0,
			"очки своей карточки не сжаты в ноль (%d px)" % int(own_rating.size.x))

	# 4. Чип процента побед на телефоне показывает текст, а не пустую пилюлю.
	var chip := board.find_child("WinChip", true, false) as Control
	if chip != null:
		var chip_label := chip.get_child(0) as Label
		if chip_label != null:
			_check(_label_fits(chip_label) and chip.size.x >= 20.0,
				"чип побед показывает текст (%s, %d px)"
				% [chip_label.text, int(chip.size.x)])

	# 5. Кружок места рисуется вручную: у StyleBoxFlat с радиусом = половине
	#    размера оставался светлый шов через весь кружок.
	var medallion := board.find_child("OwnMedallion", true, false) as Control
	_check(medallion != null and not (medallion is PanelContainer),
		"кружок места — рисованный Control, а не PanelContainer (шва нет)")
	if medallion != null:
		var medal_label := medallion.get_child(0) as Control
		_check(medal_label != null and is_equal_approx(medal_label.size.x, medallion.size.x),
			"цифра места растянута на весь кружок")

	# 6. Панель не шире экрана и не прижата к краю.
	var panel := board.find_child("Panel", true, false) as Control
	if panel != null:
		_check(panel.size.x <= host.size.x - 20.0,
			"панель не прижата к краям (%d ≤ %d)" % [int(panel.size.x), int(host.size.x)])

	board.queue_free()
	host.queue_free()
	await _wait_frames(2)


## Ширина подписи не меньше её текста (подпись не обрезана).
func _label_fits(label: Label) -> bool:
	if label == null:
		return false
	return label.text.is_empty() or label.size.x + 0.5 >= _label_text_width(label)


func _label_text_width(label: Label) -> float:
	var font: Font = label.get_theme_font("font")
	if font == null or label.text.is_empty():
		return 0.0
	return font.get_string_size(label.text, HORIZONTAL_ALIGNMENT_LEFT, -1,
		label.get_theme_font_size("font_size")).x


## Уровни достижений на ПК: список открывается на текущем уровне игрока.
func _test_desktop_achievement_levels() -> void:
	print("[desktop promotion levels]")
	var scene: PackedScene = load("res://Scenes/SupportScenes/promotion_level.tscn")
	if scene == null:
		_check(false, "окно уровней достижений (ПК) загружается")
		return
	var prev_level: int = DataManager.promotion_level
	DataManager.promotion_level = 7
	var host := Control.new()
	host.size = Vector2(900, 700)
	_host.add_child(host)
	await _wait_frames(1)
	var modal: Control = scene.instantiate()
	host.add_child(modal)
	await _wait_frames(8)
	var sc := modal.get_node_or_null("VBoxContainer/Panel/VBoxContainer/ScrollContainer") as ScrollContainer
	_check(sc != null, "в окне уровней есть прокрутка")
	if sc != null:
		_check(modal.has_method("_scroll_to_current_level"), "у окна есть автопрокрутка к уровню")
		_check(sc.scroll_horizontal > 0,
			"список уровней сразу прокручен к текущему (%d px)" % sc.scroll_horizontal)
	modal.queue_free()
	DataManager.promotion_level = prev_level
	host.queue_free()
	await _wait_frames(2)


## Окно подробностей достижения на ПК: у забранной награды есть кнопка «Забрать».
func _test_desktop_achievement_details_claim() -> void:
	print("[desktop promotion details]")
	var scene: PackedScene = load("res://Scenes/SupportScenes/details_promotion.tscn")
	if scene == null:
		_check(false, "окно подробностей достижения (ПК) загружается")
		return
	var prev_levels: Array = DataManager.promotion_progress_level.duplicate(true)
	var prev_end: Array = DataManager.promotion_progress_level_data_end.duplicate(true)
	DataManager.promotion_progress_level[0] = 1
	DataManager.promotion_progress_level_data_end[0][0] = ""

	var host := Control.new()
	host.size = Vector2(900, 700)
	_host.add_child(host)
	await _wait_frames(1)
	var modal: Control = scene.instantiate()
	host.add_child(modal)
	await _wait_frames(2)
	modal.setup(0)
	await _wait_frames(3)

	var claim := modal.find_child("ClaimRewardButton", true, false) as Button
	_check(claim != null, "у доступной награды на ПК есть кнопка «Забрать»")
	if claim != null:
		_check(claim.text.to_lower().contains("забрать"), "на кнопке написано «Забрать» (%s)" % claim.text)
		_check(claim.mouse_filter == Control.MOUSE_FILTER_STOP, "кнопка «Забрать» нажимается")

	modal.queue_free()
	DataManager.promotion_progress_level = prev_levels
	DataManager.promotion_progress_level_data_end = prev_end
	host.queue_free()
	await _wait_frames(2)


## Сетка медалей на ПК: медаль с наградой стоит первой.
func _test_desktop_achievements_grid_order() -> void:
	print("[desktop achievements grid]")
	var scene: PackedScene = load("res://Scenes/SupportScenes/promotion.tscn")
	if scene == null:
		_check(false, "экран достижений (ПК) загружается")
		return
	var prev_levels: Array = DataManager.promotion_progress_level.duplicate(true)
	var prev_end: Array = DataManager.promotion_progress_level_data_end.duplicate(true)
	var target_id: int = GameConstants.NUMBER_PROMOTION - 1
	for i in range(DataManager.promotion_progress_level.size()):
		DataManager.promotion_progress_level[i] = 0
		for tier in range(DataManager.promotion_progress_level_data_end[i].size()):
			DataManager.promotion_progress_level_data_end[i][tier] = "claimed"
	# Последняя медаль: уровень пройден, награда не забрана.
	DataManager.promotion_progress_level[target_id] = 1
	DataManager.promotion_progress_level_data_end[target_id][0] = ""

	var host := Control.new()
	host.size = Vector2(1200, 800)
	_host.add_child(host)
	await _wait_frames(1)
	var screen: Control = scene.instantiate()
	host.add_child(screen)
	await _wait_frames(4)

	var grid := screen.get_node_or_null("VBoxContainer/Panel/VBoxContainer/HBoxContainerAll/VBoxContainer/ScrollContainer/HFlowContainer")
	_check(grid != null, "сетка медалей найдена")
	if grid != null and grid.get_child_count() > 0:
		var first := grid.get_child(0) as Control
		var first_label := first.get_node_or_null("VBoxContainer/Label") as Label
		var expected: String = tr("KEY_PROMOTION_NAME_" + str(target_id + 1))
		_check(first_label != null and first_label.text == expected,
			"медаль с наградой стоит первой в сетке (%s)" % (first_label.text if first_label else "—"))
		if grid.get_child_count() > 1:
			var second := grid.get_child(1) as Control
			var second_overlay := second.get_node_or_null("ColorRect2") as Control
			_check(second_overlay == null or not second_overlay.visible,
				"остальные медали без плашки «есть что забрать»")
		# Награду забрали — медаль возвращается на своё место по порядку.
		DataManager.promotion_progress_level_data_end[target_id][0] = "claimed"
		screen.call("refresh_promotion_ui")
		await _wait_frames(4)
		var restored := grid.get_child(target_id) as Control
		var restored_label := restored.get_node_or_null("VBoxContainer/Label") as Label
		_check(restored_label != null and restored_label.text == expected,
			"после получения медаль на ПК вернулась на своё место (%s)"
				% (restored_label.text if restored_label else "—"))

	screen.queue_free()
	DataManager.promotion_progress_level = prev_levels
	DataManager.promotion_progress_level_data_end = prev_end
	host.queue_free()
	await _wait_frames(2)


## Уровни достижений на телефоне: список открывается сразу на текущем уровне,
## а не с первого — листать вручную не нужно.
func _test_mobile_achievement_levels_autoscroll() -> void:
	print("[mobile promotion levels]")
	var scene: PackedScene = load("res://Scenes/Mobile/promotion_level_mobile.tscn")
	if scene == null:
		_check(false, "окно уровней достижений (телефон) загружается")
		return
	var prev_level: int = DataManager.promotion_level
	DataManager.promotion_level = 7
	var host := Control.new()
	host.size = Vector2(460, 900)
	_host.add_child(host)
	await _wait_frames(1)
	var modal: Control = scene.instantiate()
	host.add_child(modal)
	await _wait_frames(10)
	var sc := modal.get_node_or_null("VBoxContainer/Panel/VBoxContainer/ScrollContainer") as ScrollContainer
	_check(sc != null, "в телефонном окне уровней есть прокрутка")
	if sc != null:
		_check(sc.scroll_vertical > 0,
			"список уровней на телефоне прокручен к текущему (%d px)" % sc.scroll_vertical)
		var focus := modal.get("_focus_card") as Control
		_check(focus != null, "текущий уровень найден как точка фокуса")
		if focus != null:
			var view_top: float = float(sc.scroll_vertical)
			var view_bottom: float = view_top + sc.size.y
			var card: Rect2 = focus.get_rect()
			_check(card.position.y >= view_top - 1.0 and card.position.y <= view_bottom,
				"карточка текущего уровня попадает в видимую область")
	modal.queue_free()
	DataManager.promotion_level = prev_level
	host.queue_free()
	await _wait_frames(2)


## Путь славы: список наград открывается на текущем уровне игрока, а не на первом.
func _test_glory_autoscroll() -> void:
	print("[glory autoscroll]")
	var prev_level: int = DataManager.glory_level
	var prev_progress: int = DataManager.glory_progress
	DataManager.glory_level = 10
	DataManager.glory_progress = 0
	for path in ["res://Scenes/Mobile/reward_dragon_mobile.tscn", "res://Scenes/Mobile/glory_tab.tscn"]:
		var scene: PackedScene = load(path)
		if scene == null:
			_check(false, "сцена %s загружается" % path.get_file())
			continue
		var host := Control.new()
		host.size = Vector2(460, 900)
		_host.add_child(host)
		await _wait_frames(1)
		var screen: Control = scene.instantiate()
		host.add_child(screen)
		await _wait_frames(10)
		var sc := screen.get_node_or_null("VBoxContainer/ScrollContainer") as ScrollContainer
		if sc == null:
			sc = screen.find_child("ScrollContainer", true, false) as ScrollContainer
		_check(sc != null, "в %s есть прокрутка наград" % path.get_file())
		if sc != null:
			_check(sc.scroll_vertical > 0,
				"«Путь славы» (%s) прокручен к текущему уровню (%d px)"
				% [path.get_file(), sc.scroll_vertical])
			# Тот же принцип, что на ПК: над текущим уровнем видна предыдущая строка.
			var focus_row: Control = screen.get("_focus_row") as Control
			if focus_row != null:
				_check(focus_row.position.y >= float(sc.scroll_vertical) - 1.0,
					"строка текущего уровня не обрезана сверху (%s)" % path.get_file())
				var offset: float = focus_row.position.y - float(sc.scroll_vertical)
				_check(offset >= 60.0,
					"над текущим уровнем оставлено место (%s, %.0f px)" % [path.get_file(), offset])
		screen.queue_free()
		host.queue_free()
		await _wait_frames(2)
	DataManager.glory_level = prev_level
	DataManager.glory_progress = prev_progress


## Путь славы (ПК): на кнопке покупки VIP цена идёт первой, а значок алмаза —
## сразу за ней; иконка не уезжает в начало кнопки.
func _test_vip_price_layout() -> void:
	print("[vip price]")
	var prev_vip: bool = DataManager.glory_vip
	DataManager.glory_vip = false
	var scene: PackedScene = load("res://Scenes/SupportScenes/reward_dragon.tscn")
	_check(scene != null, "сцена «Путь славы» (ПК) загружается")
	if scene == null:
		DataManager.glory_vip = prev_vip
		return
	var host := Control.new()
	host.size = Vector2(1280, 800)
	_host.add_child(host)
	await _wait_frames(1)
	var screen: Control = scene.instantiate()
	host.add_child(screen)
	await _wait_frames(6)
	var btn := screen.find_child("BtnBuyVip", true, false) as Button
	_check(btn != null, "кнопка покупки VIP найдена")
	if btn != null:
		var content := btn.get_node_or_null("PriceContent") as HBoxContainer
		_check(content != null, "цена и валюта собраны своей раскладкой")
		_check(btn.icon == null, "у кнопки нет уезжающей в начало иконки")
		if content != null and content.get_child_count() >= 2:
			var first := content.get_child(0)
			var second := content.get_child(1)
			_check(first is Label, "первой идёт цена")
			_check(second is TextureRect, "значок алмаза — сразу после цены")
			_check((first as Label).text.replace(" ", "").contains(str(GameConstants.GLORY_VIP_COST_DIAMONDS)),
				"на кнопке видна стоимость (%s)" % (first as Label).text)
			var icon := second as TextureRect
			_check(icon.texture != null, "значок валюты — настоящая картинка алмаза")
	var dialog = load("res://Systems/GloryVipDialog.gd").new()
	_check(dialog != null, "диалог покупки VIP создаётся")
	if dialog != null:
		dialog.is_mobile_ui = false
		_host.add_child(dialog)
		await _wait_frames(3)
		var buy := dialog.find_child("BtnBuyVip", true, false) as Button
		_check(buy != null, "в диалоге есть кнопка покупки")
		if buy != null:
			var buy_content := buy.get_node_or_null("BuyContent") as HBoxContainer
			_check(buy_content != null, "в диалоге цена и валюта тоже своей раскладкой")
			if buy_content != null and buy_content.get_child_count() >= 2:
				_check(buy_content.get_child(0) is Label and buy_content.get_child(1) is TextureRect,
					"в диалоге значок алмаза стоит после цены")
		var not_enough: String = str(dialog.call("_not_enough_text", 500, true))
		_check(not_enough == "Не хватает ещё 500 алмазов", "валюта названа словом (%s)" % not_enough)
		_check(not not_enough.contains("💎") and not not_enough.contains("◆"),
			"в тексте нет «нарисованного» значка валюты")
		dialog.queue_free()
		await _wait_frames(2)
	screen.queue_free()
	host.queue_free()
	await _wait_frames(2)
	DataManager.glory_vip = prev_vip


func _source_contains(path: String, needle: String) -> bool:
	var file := FileAccess.open(path, FileAccess.READ)
	if file == null:
		return false
	var text: String = file.get_as_text()
	file.close()
	return text.contains(needle)


## Индикатор Арсенала: гаснет от просмотра подробностей, а не от нехватки денег
## и не от «всё улучшено». Плюс сетка пересобирается сразу после просмотра.
func _test_arsenal_badge_after_view() -> void:
	print("[arsenal badge]")
	var tower_id := "Turret_1T1"
	var saved_badges: Variant = DataManager.data.get("BadgeSeen", {}).duplicate(true)
	var saved_money: int = DataManager.data_money
	var data: Dictionary = {
		"have": true,
		"level": 0,
		"cards": TowerCards.get_cards_needed(0),
		"ability": [false, false, false],
	}
	BadgeSeen.clear()
	_check(NotificationBadges.tower_badge_count(0, data) == 1, "индикатор виден, пока карточку не открывали")
	DataManager.data_money = 0
	_check(NotificationBadges.tower_badge_count(0, data) == 1, "индикатор не зависит от нехватки денег")
	DataManager.data_money = saved_money
	BadgeSeen.mark_tower_seen(0, data)
	_check(NotificationBadges.tower_badge_count(0, data) == 0, "после просмотра подробностей индикатор гаснет")
	BadgeSeen.mark_tower_seen(0, data)
	_check(NotificationBadges.tower_badge_count(0, data) == 0, "повторный просмотр ничего не ломает")
	_check(_source_contains("res://Scenes/SupportScenes/turret_max.gd", "tree_exited.connect"),
		"ПК: сетка Арсенала пересобирается после закрытия подробностей")
	_check(_source_contains("res://Scenes/Mobile/turret_max_choose.gd", "tree_exited.connect"),
		"мобилка: сетка Арсенала пересобирается после закрытия подробностей")
	DataManager.data["BadgeSeen"] = saved_badges if typeof(saved_badges) == TYPE_DICTIONARY else {"towers": {}, "spells": {}}
	_check(NotificationBadges.tower_badge_count(0, data) <= 1, "состояние индикаторов восстановлено")
	DataManager.data.erase("BadgeSeen") if tower_id.is_empty() else null


## Задания: готовое к получению поднимается наверх, после получения — обратно.
func _test_task_claim_order() -> void:
	print("[tasks order]")
	var saved_period: Variant = TasksManager.list_tasks_you.duplicate(true)
	var rows: Array = []
	for i in range(11):
		rows.append(["task_%d" % i, 10.0, 0.0, 0, 0])
	rows[2] = ["task_2", 10.0, 10.0, 0, 0]
	TasksManager.list_tasks_you = rows
	var order: Array = TasksManager.period_task_order(0)
	_check(order.size() > 0 and int(order[0]) == 2, "ежедневное: готовое задание поднято наверх")
	_check(order.size() > 1 and int(order[1]) == 0, "остальные идут в исходном порядке")
	rows[2][4] = 1
	TasksManager.list_tasks_you = rows
	var order_claimed: Array = TasksManager.period_task_order(0)
	_check(order_claimed.size() > 0 and int(order_claimed[0]) == 0, "после получения задание вернулось на место")
	var weekly: Array = TasksManager.period_task_order(1)
	_check(weekly.size() > 0 and int(weekly[0]) == 4, "еженедельные: порядок по умолчанию")
	TasksManager.list_tasks_you = saved_period

	var saved_career: Variant = TasksManager.daily_task_career.duplicate(true)
	var saved_career_you: Variant = TasksManager.daily_task_career_you.duplicate(true)
	TasksManager.daily_task_career = [[1, "a", 10, 0, 0], [1, "b", 10, 0, 0]]
	TasksManager.daily_task_career_you = [[1, "a", 0, 0, 0], [1, "b", 10, 0, 0]]
	var career_order: Array = TasksManager.career_task_order(1)
	_check(career_order.size() == 2 and int(career_order[0]) == 1, "карьера: готовое задание поднято наверх")
	TasksManager.daily_task_career_you = [[1, "a", 0, 0, 0], [1, "b", 0, 1, 0]]
	var career_after: Array = TasksManager.career_task_order(1)
	_check(career_after.size() == 2 and int(career_after[0]) == 0, "карьера: после получения порядок восстановлен")
	TasksManager.daily_task_career = saved_career
	TasksManager.daily_task_career_you = saved_career_you


## Медали: карточка с готовой наградой поднимается в начало сетки.
func _test_medals_reorder() -> void:
	print("[medals order]")
	var saved_level: int = int(DataManager.promotion_progress_level[1]) if DataManager.promotion_progress_level.size() > 1 else 0
	var saved_end: Variant = DataManager.promotion_progress_level_data_end[1].duplicate(true) if DataManager.promotion_progress_level_data_end.size() > 1 else []
	if DataManager.promotion_progress_level.size() > 1:
		DataManager.promotion_progress_level[1] = 1
	if DataManager.promotion_progress_level_data_end.size() > 1:
		DataManager.promotion_progress_level_data_end[1] = ["", "", "", "", ""]
	var grid := HBoxContainer.new()
	add_child(grid)
	for i in range(3):
		var dummy := Control.new()
		dummy.name = "Card%d" % i
		grid.add_child(dummy)
	var screen = load("res://Scenes/SupportScenes/promotion.gd").new()
	screen.call("_reorder_grid_by_ready", grid)
	_check(grid.get_child_count() == 3, "в сетке те же карточки")
	_check(str(grid.get_child(0).name) == "Card1", "медаль с готовой наградой поднялась наверх (%s)" % grid.get_child(0).name)
	_check(str(grid.get_child(1).name) == "Card0", "остальные сохранили порядок")
	screen.free()
	grid.queue_free()
	if DataManager.promotion_progress_level.size() > 1:
		DataManager.promotion_progress_level[1] = saved_level
	if DataManager.promotion_progress_level_data_end.size() > 1:
		DataManager.promotion_progress_level_data_end[1] = saved_end
	_check(_source_contains("res://Scenes/Mobile/promo_tab.gd", "_reorder_cards_by_ready"),
		"мобилка: та же сортировка медалей")


## На вкладке «Вооружение» индикатора быть не должно вовсе.
func _test_deck_badge_absent() -> void:
	print("[deck badge]")
	_check(NotificationBadges.count_ready_deck() == 0, "у «Вооружения» нет индикатора")

## Вкладка арсенала не запоминается: магазин всегда открывается на первой.
func _test_shop_tab_not_remembered() -> void:
	print("[shop tab]")
	_check(_source_contains("res://Scenes/SupportScenes/shop.gd", "current_tab = 0"),
		"магазин сбрасывает вкладку при открытии")
	_check(_source_contains("res://Scenes/SupportScenes/shop.gd", "open_shop()"),
		"магазин открывается на вкладке магазина")

var _modal_changed: int = 0

func _on_modal_changed() -> void:
	_modal_changed += 1

## Закрытие карточки заклинания без покупки тоже гасит индикатор.
func _test_spell_modal_close_refreshes() -> void:
	print("[spell modal]")
	var keys: Array = SpellCatalog.get_implemented_spell_keys()
	if keys.is_empty():
		_check(false, "есть реализованные заклинания")
		return
	var spell_key := str(keys[0])
	_modal_changed = 0
	var modal = SpellInfoModal.show_modal(_host, spell_key, false, Callable(self, "_on_modal_changed"))
	_check(modal != null, "карточка заклинания открывается")
	await _wait_frames(3)
	if modal != null and is_instance_valid(modal):
		modal.call("close")
	await _wait_frames(2)
	_check(_modal_changed >= 1, "закрытие карточки сообщает магазину об обновлении (%d)" % _modal_changed)
	BadgeSeen.clear()
	BadgeSeen.mark_spell_seen(spell_key)
	_check(NotificationBadges.spell_badge_count(spell_key) <= 0, "индикатор заклинания после просмотра гаснет")
	BadgeSeen.clear()

## «Путь славы» (ПК): автоскролл встаёт на уровень ниже — текущий уровень
## целиком в кадре, а сверху видна предыдущая строка.
func _test_glory_scroll_desktop() -> void:
	print("[glory scroll desktop]")
	var prev_level: int = DataManager.glory_level
	var prev_progress: int = DataManager.glory_progress
	DataManager.glory_level = 6
	DataManager.glory_progress = 0
	var scene: PackedScene = load("res://Scenes/SupportScenes/reward_dragon.tscn")
	_check(scene != null, "сцена «Путь славы» (ПК) загружается")
	if scene != null:
		var host := Control.new()
		host.size = Vector2(1280, 800)
		_host.add_child(host)
		await _wait_frames(1)
		# Как в игре: «Путь славы» лежит в Menu.tscn и на старте СКРЫТ.
		var screen: Control = scene.instantiate()
		screen.visible = false
		host.add_child(screen)
		screen.set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
		screen.size = Vector2(1280, 800)
		await _wait_frames(10)
		screen.visible = true
		await _wait_frames(20)
		var scroll := screen.get("scroll_container") as ScrollContainer
		var rewards := screen.get("rewards_container") as VBoxContainer
		_check(scroll != null and rewards != null, "в сцене есть список наград")
		if scroll != null and rewards != null:
			_check(scroll.scroll_vertical > 0, "список прокручен к текущему уровню (%d px)" % scroll.scroll_vertical)
			var scroll_top: float = scroll.get_global_rect().position.y
			var scroll_bottom: float = scroll.get_global_rect().end.y
			var current_row: Control = null
			var prev_row: Control = null
			for child in rewards.get_children():
				var label := child.get_node_or_null("Control/Romb/Label") as Label
				if label == null:
					continue
				if label.text == "7":
					current_row = child as Control
				elif label.text == "6":
					prev_row = child as Control
			_check(current_row != null, "строка текущего уровня найдена")
			if current_row != null:
				var rect: Rect2 = current_row.get_global_rect()
				var visible_h: float = scroll.get_global_rect().size.y
				_check(rect.position.y >= scroll_top - 1.0,
					"верх текущего уровня не обрезан краем списка")
				if rect.size.y <= visible_h - 1.0:
					_check(rect.end.y <= scroll_bottom + 1.0, "текущий уровень целиком в кадре")
				else:
					_check(true, "строка выше окна списка — проверяем только верх")
				_check(rect.position.y - scroll_top >= 60.0,
					"над текущим уровнем оставлено место (%.0f px)" % (rect.position.y - scroll_top))
			if prev_row != null:
				_check(prev_row.get_global_rect().end.y > scroll_top,
					"предыдущий уровень виден сверху")
			# Перестройка строк (например, пришёл опыт славы) не должна
			# откатывать список на первый уровень.
			var scroll_before: int = scroll.scroll_vertical
			screen.call("_update_ui")
			await _wait_frames(8)
			_check(abs(scroll.scroll_vertical - scroll_before) <= 3,
				"после перестройки список остался на уровне (было %d, стало %d)" % [scroll_before, scroll.scroll_vertical])
			# При изменении уровня (например, подгрузился прогресс из облака)
			# список должен прокрутиться к новому текущему уровню.
			DataManager.glory_level = 15
			DataManager.glory_changed.emit()
			await _wait_frames(15)
			_check(scroll.scroll_vertical < scroll_before - 200,
				"при смене уровня список прокрутился к новому уровню (было %d, стало %d)" % [scroll_before, scroll.scroll_vertical])
		screen.queue_free()
		host.queue_free()
		await _wait_frames(2)
	DataManager.glory_level = prev_level
	DataManager.glory_progress = prev_progress


## Индикатор Арсенала в главном меню (ПК) снова есть и работает по просмотру.
func _test_menu_arsenal_badge() -> void:
	print("[menu arsenal badge]")
	_check(_source_contains("res://Scenes/UI/Menu.gd", "NotificationBadges.set_desktop_badge(but_arsenal, NotificationBadges.count_ready_shop()"),
		"кнопка Арсенала в меню берёт индикатор из count_ready_shop")
	var data: Dictionary = {
		"have": true,
		"level": 0,
		"cards": TowerCards.get_cards_needed(0),
		"ability": [false, false, false],
	}
	BadgeSeen.clear()
	_check(NotificationBadges.tower_badge_count(0, data) > 0, "непросмотренная башня даёт индикатор")
	_check(NotificationBadges.count_ready_shop() > 0, "в меню индикатор Арсенала не нулевой")
	BadgeSeen.mark_tower_seen(0, data)
	_check(NotificationBadges.tower_badge_count(0, data) == 0, "после просмотра башня индикатор не даёт")
	BadgeSeen.clear()


## ПК-версия PvP против ИИ больше не зависит от внешнего ai_server.exe.
func _test_desktop_pvp_ai_without_server() -> void:
	print("[desktop pvp ai]")
	var path := "res://Scenes/UI/pvp_ai_scene.gd"
	_check(_source_contains(path, "AIManager.has_server_exe()"),
		"внешний сервер подключается только если он есть в сборке")
	_check(_source_contains(path, "AIPlayerController.new()"), "ПК-сцена запускает встроенный ИИ, как раньше")
	# UI: на ПК общей полосы быть не должно — только на мобилках.
	_check(not _source_contains(path, "MobileHudMerge.merge"), "ПК-сцена PvP-AI не сливает полосы")
	_check(not _source_contains("res://Scenes/UI/pvp_game_scene.gd", "MobileHudMerge.merge"),
		"ПК-сцена PvP не сливает полосы")
	_check(_source_contains("res://Scenes/Mobile/pvp_ai_scene_mobile.gd", "MobileHudMerge.merge"),
		"мобильная сцена PvP-AI по-прежнему с общей полосой")


## ESC / «назад» открывает меню с предложением выйти в ЛЮБОМ режиме боя.
func _test_pause_menu_in_all_modes() -> void:
	print("[pause menu all modes]")
	var scenes: Array = [
		"res://Scenes/UI/pvp_game_scene.gd",
		"res://Scenes/UI/pvp_ai_scene.gd",
		"res://Scenes/Mobile/pvp_game_scene_mobile.gd",
		"res://Scenes/Mobile/pvp_ai_scene_mobile.gd",
	]
	for path in scenes:
		_check(_source_contains(path, "_install_pause_menu()"),
			"меню паузы создаётся в бою (%s)" % path.get_file())
		_check(_source_contains(path, "func is_campaign_pause_menu_open"),
			"сцена умеет сказать, открыто ли меню (%s)" % path.get_file())
		_check(_source_contains(path, "func leave_battle_from_pause"),
			"выход из боя по кнопке меню (%s)" % path.get_file())
	_check(not _source_contains("res://Controllers/CampaignPauseMenu.gd",
		"GameSession.game_mode not in [GameConstants.GameMode.CAMPAIGN, GameConstants.GameMode.SANDBOX, GameConstants.GameMode.RANDOM_MODIFIERS]"),
		"ESC в меню паузы больше не ограничен режимами")

	# Само меню реально открывается и закрывается.
	var fake := Node.new()
	add_child(fake)
	var menu = load("res://Controllers/CampaignPauseMenu.gd").new()
	add_child(menu)
	menu.call("initialize", fake)
	_check(menu.has_method("open_menu"), "меню умеет открываться")
	menu.call("open_menu")
	await _wait_frames(2)
	_check(bool(menu.get("visible")), "меню паузы открылось")
	menu.call("open_menu")
	await _wait_frames(2)
	_check(not bool(menu.get("visible")), "повторный ESC закрывает меню")
	get_tree().paused = false
	menu.queue_free()
	fake.queue_free()
	await _wait_frames(1)


## Настоящий путь игрока: главное меню → «Путь славы» (Menu.reward()).
## Раньше после открытия список стоял на первом уровне.
func _test_glory_scroll_from_menu() -> void:
	print("[glory scroll from menu]")
	var prev_level: int = DataManager.glory_level
	DataManager.glory_level = 12
	var scene: PackedScene = load("res://Scenes/UI/Menu.tscn")
	if scene == null:
		_check(false, "меню загружается")
		DataManager.glory_level = prev_level
		return
	var menu: Control = scene.instantiate()
	_host.add_child(menu)
	await _wait_frames(20)
	var reward_panel: Control = menu.get_node_or_null("Reward") as Control
	_check(reward_panel != null, "в меню есть панель «Путь славы»")
	if reward_panel != null:
		menu.call("reward")
		await _wait_frames(25)
		var sc := reward_panel.get_node_or_null("VBoxContainer/ScrollContainer") as ScrollContainer
		_check(sc != null, "у панели есть прокрутка")
		if sc != null:
			_check(sc.scroll_vertical > 0,
				"после открытия список прокручен к текущему уровню (%d px)" % sc.scroll_vertical)
			var rewards := reward_panel.get_node_or_null("VBoxContainer/ScrollContainer/Rewards") as VBoxContainer
			var current_row: Control = null
			if rewards != null:
				for child in rewards.get_children():
					var label := child.get_node_or_null("Control/Romb/Label") as Label
					if label != null and label.text == "13":
						current_row = child as Control
						break
			_check(current_row != null, "строка текущего уровня найдена в меню")
			if current_row != null and sc != null:
				var row_top: float = current_row.get_global_rect().position.y
				var top_edge: float = sc.get_global_rect().position.y
				_check(row_top >= top_edge - 1.0, "верх строки не обрезан краем списка")
				_check(row_top - top_edge >= 60.0,
					"над текущим уровнем оставлено место (%.0f px)" % (row_top - top_edge))
		# Повторное открытие (закрыли и открыли снова) тоже встаёт на уровень.
		reward_panel.visible = false
		await _wait_frames(5)
		reward_panel.visible = true
		await _wait_frames(20)
		var sc2 := reward_panel.get_node_or_null("VBoxContainer/ScrollContainer") as ScrollContainer
		if sc2 != null:
			_check(sc2.scroll_vertical > 0, "после повторного открытия список снова на уровне")
	menu.queue_free()
	await _wait_frames(3)
	DataManager.glory_level = prev_level
