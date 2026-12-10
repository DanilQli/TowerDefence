# Tests/MobileNavLayoutTests.gd
## Раскладка мобильного нижнего меню: 5 кнопок внизу + «Достижения» справа на высоте «Подарков».
## Запуск: Tests/run_mobile_nav_tests.sh
extends Node

const MENU_SCENE := "res://Scenes/Mobile/Menu_mobile.tscn"

var _failures: int = 0
var _checks: int = 0
var _menu: Control = null


func _check(condition: bool, label: String) -> void:
	_checks += 1
	if condition:
		print("  ok: ", label)
	else:
		_failures += 1
		printerr("  FAIL: ", label)


func _ready() -> void:
	print("=== Mobile nav layout tests ===")
	await _wait_frames(2)
	_menu = load(MENU_SCENE).instantiate()
	add_child(_menu)
	await _wait_frames(6)

	_test_bottom_bar_count()
	_test_promo_placement()
	await _test_promo_card_badge()
	await _test_promo_visibility()
	await _test_navigation()

	print("checks: %d, failures: %d" % [_checks, _failures])
	if _failures == 0:
		print("MOBILE_NAV_TESTS PASS")
	else:
		print("MOBILE_NAV_TESTS FAIL")
	get_tree().quit(0 if _failures == 0 else 1)


func _wait_frames(count: int) -> void:
	for i in range(count):
		await get_tree().process_frame


func _test_bottom_bar_count() -> void:
	var bar := _menu.get_node_or_null("BottomBar/HBoxContainer") as HBoxContainer
	_check(is_instance_valid(bar), "BottomBar/HBoxContainer найден")
	if not is_instance_valid(bar):
		return
	var names: Array[String] = []
	for child in bar.get_children():
		if child is Button:
			names.append(String(child.name))
	_check(names.size() == 5, "в нижнем меню ровно 5 кнопок (найдено %d: %s)" % [names.size(), str(names)])
	var expected := ["BtnNavShop", "BtnNavArsenal", "BtnFight", "BtnNavDeck", "BtnNavGlory"]
	_check(names == expected, "состав нижнего меню: %s" % str(expected))
	_check(not names.has("BtnNavPromo"), "«Достижения» больше не в нижнем меню")


func _test_promo_placement() -> void:
	var promo := _menu.get_node_or_null("ContentArea/RightSideButtons/BtnNavPromo") as Button
	var gift := _menu.get_node_or_null("ContentArea/TabBattle/SideButtons/DailyGiftButton") as Button
	_check(is_instance_valid(promo), "BtnNavPromo существует в RightSideButtons")
	_check(is_instance_valid(gift), "DailyGiftButton найден")
	if not (is_instance_valid(promo) and is_instance_valid(gift)):
		return

	var promo_rect := promo.get_global_rect()
	var gift_rect := gift.get_global_rect()
	_check(absf(promo_rect.position.y - gift_rect.position.y) <= 2.0,
		"высота совпадает с «Подарками» (promo y=%.1f, gift y=%.1f)" % [promo_rect.position.y, gift_rect.position.y])
	_check(absf(promo_rect.size.y - gift_rect.size.y) <= 2.0,
		"размер кнопки как у «Подарков» (%.1f / %.1f)" % [promo_rect.size.y, gift_rect.size.y])

	var view_w := float(_menu.size.x)
	_check(absf((view_w - promo_rect.end.x) - 20.0) <= 3.0,
		"кнопка прижата к правому краю (зазор %.1f px)" % (view_w - promo_rect.end.x))
	_check(promo_rect.position.x > view_w * 0.5,
		"кнопка находится в правой части экрана (x=%.1f из %.1f)" % [promo_rect.position.x, view_w])
	_check(promo.get_child_count() > 0 and promo.find_child("IconTexture", true, false) != null,
		"у кнопки есть иконка")
	var label := promo.find_child("Label", true, false) as Label
	_check(is_instance_valid(label) and label.text == "KEY_PROMOTION", "подпись кнопки — KEY_PROMOTION")

	var juice = load("res://Scenes/Mobile/MobileUIJuice.gd")
	var stars_path := str(juice.PILL_PATHS.get("stars", ""))
	_check(not stars_path.is_empty() and _menu.get_node_or_null(stars_path) != null,
		"цель анимации «звёзды» указывает на кнопку Достижений (%s)" % stars_path)


func _test_promo_card_badge() -> void:
	# Значок «есть не забранная награда» на карточке достижения: плашка в правом
	# верхнем углу, привязана якорями и не вылезает за карточку.
	var host := Control.new()
	host.size = Vector2(310, 386)
	add_child(host)
	var card := load("res://Scenes/Mobile/panel_promotion_mobile.tscn").instantiate() as Control
	host.add_child(card)
	await _wait_frames(3)
	card.setup(0, false)
	await _wait_frames(3)

	var ready: int = NotificationBadges.count_ready_promotion_card_tiers(0)
	var badge := card.get_node_or_null("ReadyBadge") as PanelContainer
	_check(ready <= 0 or is_instance_valid(badge), "плашка на карточке появляется, когда есть что забрать")
	_check(ready > 0 or not is_instance_valid(badge) or not badge.visible,
		"без не забранных наград плашки на карточке нет")

	# Геометрию проверяем на принудительном значке — она не зависит от прогресса.
	var geo := NotificationBadges.set_desktop_badge(card, 1, "ReadyBadge", -10.0, 8.0, 26.0)
	if is_instance_valid(geo):
		card._layout_tier_counter(geo)
	await _wait_frames(2)
	if is_instance_valid(geo):
		_check(geo.anchor_left == 1.0 and geo.anchor_right == 1.0 and geo.anchor_top == 0.0,
			"плашка привязана к правому верхнему углу карточки (не съезжает)")
		var badge_rect0 := geo.get_global_rect()
		var card_rect0 := card.get_global_rect()
		_check(badge_rect0.position.x > card_rect0.position.x + card_rect0.size.x * 0.5
			and badge_rect0.position.y < card_rect0.position.y + card_rect0.size.y * 0.5,
			"плашка именно в правом верхнем углу карточки (а не экрана)")
		var badge_rect := geo.get_global_rect()
		var card_rect := card.get_global_rect()
		_check(badge_rect.position.x >= card_rect.position.x - 0.51
			and badge_rect.position.y >= card_rect.position.y - 0.51
			and badge_rect.end.x <= card_rect.end.x + 0.51
			and badge_rect.end.y <= card_rect.end.y + 0.51,
			"плашка целиком внутри карточки")
		_check(geo is PanelContainer and geo.get_node_or_null("CountLabel") != null,
			"плашка — панель с числом, а не голый Label")
		var counter := card.get_node_or_null("HBoxContainer2") as Control
		if is_instance_valid(counter):
			_check(not badge_rect.intersects(counter.get_global_rect()),
				"плашка не перекрывает счётчик уровней «4 / 5»")
		var medal := card.get_node_or_null("VBoxContainer/HBoxContainer/NinePatchRect") as Control
		if is_instance_valid(medal):
			_check(not badge_rect.intersects(medal.get_global_rect()), "плашка не наезжает на медаль")
		var bar := card.get_node_or_null("VBoxContainer/TextureProgressBar") as Control
		if is_instance_valid(bar):
			_check(not badge_rect.intersects(bar.get_global_rect()),
				"плашка не перекрывает полосу прогресса")
	else:
		_check(false, "плашка не создалась")
	host.queue_free()


func _test_promo_visibility() -> void:
	var holder := _menu.get_node_or_null("ContentArea/RightSideButtons") as VBoxContainer
	_check(is_instance_valid(holder), "RightSideButtons найден")
	if not is_instance_valid(holder):
		return
	var deck_btn := _menu.get_node_or_null("BottomBar/HBoxContainer/BtnNavDeck") as Button
	var glory_btn := _menu.get_node_or_null("BottomBar/HBoxContainer/BtnNavGlory") as Button
	if is_instance_valid(deck_btn):
		# Нижняя кнопка подписана «Клан» и открывает окно клана на весь экран.
		deck_btn.emit_signal("pressed")
		await _wait_frames(4)
		var clan_dialog := _menu.get_node_or_null("ClanDialog")
		_check(clan_dialog != null, "кнопка «Клан» открывает окно клана")
		_check(not holder.visible, "с открытым окном клана плавающая кнопка скрыта")
		if clan_dialog != null:
			# Окно не должно перекрывать шапку с ником и валютой.
			var top_bar := _menu.get_node_or_null("TopBar") as Control
			var dial_panel := clan_dialog.get_node_or_null("Panel") as Control
			if top_bar != null and dial_panel != null:
				_check(dial_panel.get_global_rect().position.y >= top_bar.get_global_rect().end.y - 1.0,
					"окно клана начинается ниже шапки с ником и монетами (%.0f ≥ %.0f)"
					% [dial_panel.get_global_rect().position.y, top_bar.get_global_rect().end.y])
			deck_btn.emit_signal("pressed")
			await _wait_frames(4)
			_check(_menu.get_node_or_null("ClanDialog") == null, "повторное нажатие закрывает окно клана")
			_check(holder.visible, "после закрытия окна плавающая кнопка снова видна")
	if is_instance_valid(glory_btn):
		glory_btn.emit_signal("pressed")
		await _wait_frames(4)


func _test_navigation() -> void:
	var promo := _menu.get_node_or_null("ContentArea/RightSideButtons/BtnNavPromo") as Button
	var holder := _menu.get_node_or_null("ContentArea/RightSideButtons") as VBoxContainer
	var battle := _menu.get_node_or_null("ContentArea/TabBattle") as Control
	var promo_tab := _menu.get_node_or_null("ContentArea/TabPromo") as Control
	if not (is_instance_valid(promo) and is_instance_valid(battle) and is_instance_valid(promo_tab)):
		_check(false, "не найдены узлы для проверки навигации")
		return
	promo.emit_signal("pressed")
	await _wait_frames(4)
	_check(promo_tab.visible and not battle.visible, "нажатие открывает вкладку «Достижения»")
	# Вкладка достижений нарисована на z_index = 1 и всегда перекрывает плавающую
	# кнопку, поэтому на своём экране кнопка (и её значок неполученной награды)
	# должна быть скрыта — иначе значок висит поверх окна списка достижений.
	_check(not holder.visible, "на вкладке «Достижения» плавающая кнопка и её значок скрыты")
	await _test_promo_badge_stays_inside_tab(promo)
	await get_tree().create_timer(0.6).timeout
	promo.emit_signal("pressed")
	await _wait_frames(4)
	_check(battle.visible and not promo_tab.visible, "повторное нажатие возвращает на главный экран")
	_check(holder.visible, "на главном экране плавающая кнопка снова видна")
	await _test_promo_badge_visible_on_battle(promo)


func _test_promo_badge_stays_inside_tab(promo: Button) -> void:
	# Значок «есть что забрать» на кнопке достижений живёт в том же слое, что и
	# значки остальных кнопок, и не должен висеть над окном списка достижений.
	var juice = load("res://Scenes/Mobile/MobileUIJuice.gd")
	var badge: Control = juice.set_badge(promo, 1)
	var bar_btn := _menu.get_node_or_null("BottomBar/HBoxContainer/BtnNavShop") as Button
	var bottom_badge: Control = null
	if is_instance_valid(bar_btn):
		bottom_badge = juice.set_badge(bar_btn, 1)
	await _wait_frames(2)
	if not is_instance_valid(badge):
		_check(false, "значок кнопки «Достижения» не создался")
		return
	_check(not badge.is_visible_in_tree(), "значок кнопки «Достижения» не висит над окном достижений")
	if is_instance_valid(bottom_badge):
		_check(badge.z_index == bottom_badge.z_index,
			"z-индекс значка как у остальных кнопок (%d / %d)" % [badge.z_index, bottom_badge.z_index])
		bottom_badge.visible = false


func _test_promo_badge_visible_on_battle(promo: Button) -> void:
	# На главном экране индикатор неполученной награды должен быть виден как раньше.
	var juice = load("res://Scenes/Mobile/MobileUIJuice.gd")
	var badge: Control = juice.set_badge(promo, 1)
	await _wait_frames(2)
	if not is_instance_valid(badge):
		_check(false, "значок кнопки «Достижения» не создался на главном экране")
		return
	_check(badge.is_visible_in_tree(), "на главном экране значок «Достижения» виден")
	badge.visible = false
