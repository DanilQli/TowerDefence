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
		_check(rating_icon != null, "в десктопном меню есть кнопка рейтинга (🏆)")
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
