# Tests/RewardRevealTests.gd
## Награда промокода: карты из ответа сервера реально попадают игроку
## и показываются иконками снизу (как в Dead by Daylight), а не строками.
extends Node

const DIALOG_PATH := "res://Systems/PromoCodeDialog.gd"
const REVEAL_PATH := "res://Systems/RewardReveal.gd"

var errors: int = 0


func check(ok: bool, msg: String) -> void:
	if ok:
		print("PASS: ", msg)
	else:
		errors += 1
		printerr("FAIL: ", msg)


func _ready() -> void:
	await get_tree().process_frame

	# --- 1. Раскладка карт из серверного ответа ------------------------------
	var tower_before: int = int(DataManager.tower_data["Turret_1T1"]["cards"])
	var last_tower_before: int = int(DataManager.tower_data["Turret_20T1"]["cards"])
	DataManager.ensure_spell_entry("spell_1")
	DataManager.ensure_spell_entry("spell_25")
	var spell1_before: int = int(DataManager.spell_data["spell_1"].get("cards", 0))
	var spell25_before: int = int(DataManager.spell_data["spell_25"].get("cards", 0))

	var dialog: Node = load(DIALOG_PATH).new()
	dialog.set("_is_ru", true)
	var cards := {
		"Turret_1T1": 20,
		"Turret_20T1": 20,
		"spell_1": 20,
		"spell_25": 20,
		"Turret_99T1": 5,   # заведомо несуществующая башня
		"spell_999": 5,     # заведомо несуществующее заклинание
	}
	var applied: Dictionary = dialog.call("_apply_cards", cards)
	check(int(applied["tower_total"]) == 40, "карты башен начислены: 40")
	check(int(applied["tower_kinds"]) == 2, "видов башен: 2")
	check(int(applied["spell_total"]) == 40, "карты заклинаний начислены: 40")
	check(int(applied["spell_kinds"]) == 2, "видов заклинаний: 2")
	check(int(applied["unknown"]) == 10, "неизвестные ключи отброшены: 10")
	check(int(DataManager.tower_data["Turret_1T1"]["cards"]) == tower_before + 20, "Turret_1T1 +20 в данных")
	check(int(DataManager.tower_data["Turret_20T1"]["cards"]) == last_tower_before + 20, "Turret_20T1 +20 в данных")
	check(int(DataManager.spell_data["spell_1"].get("cards", 0)) == spell1_before + 20, "spell_1 +20 в данных")
	check(int(DataManager.spell_data["spell_25"].get("cards", 0)) == spell25_before + 20, "spell_25 +20 в данных")
	check(not DataManager.tower_data.has("Turret_99T1"), "несуществующая башня не создана")

	# Полный набор тестового промокода: 20 башен × 20 и 25 заклинаний × 20.
	var big := {}
	for i in range(1, 21):
		big["Turret_%dT1" % i] = 20
	for i in range(1, 26):
		big["spell_%d" % i] = 20
	var applied_big: Dictionary = dialog.call("_apply_cards", big)
	check(int(applied_big["tower_total"]) == 400, "полный код: 400 карт башен")
	check(int(applied_big["tower_kinds"]) == 20, "полный код: 20 видов башен")
	check(int(applied_big["spell_total"]) == 500, "полный код: 500 карт заклинаний")
	check(int(applied_big["spell_kinds"]) == 25, "полный код: 25 видов заклинаний")
	check(int(applied_big["unknown"]) == 0, "полный код: нет отброшенных ключей")
	check(int(applied_big["tower_per_kind"]) == 20 and int(applied_big["spell_per_kind"]) == 20, "по 20 карт каждого вида")

	# Общая сумма не должна превысить то, что выдал сервер (900 карт).
	check(int(applied_big["tower_total"]) + int(applied_big["spell_total"]) == 900, "всего 900 карт, как в сервере")
	dialog.free()

	# --- 2. Лента наград: иконки выезжают снизу ------------------------------
	var reveal_script: GDScript = load(REVEAL_PATH)
	var items: Array = [
		{"icon": load("res://Assets/Button/money.png"), "amount": "+5000", "caption": "Монеты", "accent": Color("ffd76a")},
		{"icon": load("res://Assets/UI/diamond.png"), "amount": "+999", "caption": "Алмазы", "accent": Color("78dcef")},
		{"icon": load("res://Assets/Icons/card_buy_what_2.png"), "amount": "+400", "caption": "Карты башен", "accent": Color("ffb15e")},
		{"icon": load("res://Assets/Icons/card_buy_what_3.png"), "amount": "+500", "caption": "Карты заклинаний", "accent": Color("b79bff")},
		{"icon": load("res://Assets/TowerSkins/turret_02/promo_star/stage_08.png"), "amount": "Скин", "caption": "Звёздный зайчик", "accent": Color("ffb7e6")},
	]
	var layer: CanvasLayer = reveal_script.call("show_items", items, "Промокод активирован!")
	check(layer != null, "лента наград создана")
	await get_tree().process_frame
	await get_tree().process_frame
	var root: Control = layer.get_node_or_null("RewardRevealRoot")
	check(root != null, "корень ленты существует")
	var grid: GridContainer = null
	var title: Label = null
	for child in root.get_children():
		if child is GridContainer:
			grid = child
		elif child is Label and (child as Label).text == "Промокод активирован!":
			title = child
	check(title != null, "заголовок ленты на месте")
	check(grid != null, "сетка иконок на месте")
	check(grid.get_child_count() == items.size(), "по одной карточке на каждую награду: %d" % items.size())

	# Лента стартует за нижним краем экрана: проверяем записанную точку старта
	# (сама сетка к этому моменту уже в пути — headless бежит быстро).
	var vp_height: float = root.get_viewport_rect().size.y
	var rise_from: float = float(layer.get("_rise_from_y"))
	check(rise_from >= vp_height, "лента стартует за нижним краем (%.0f ≥ %.0f)" % [rise_from, vp_height])
	var pops: Array = layer.get("_pop_scales")
	check(pops.size() == items.size(), "масштаб задан для каждой карточки: %d" % pops.size())
	var pops_ok := true
	for value in pops:
		if float(value) >= 0.9:
			pops_ok = false
	check(pops_ok, "карточки появляются уменьшенными и растут")

	var first_chip: Control = grid.get_child(0) as Control
	var icon_ok := false
	for node in first_chip.find_children("*", "TextureRect", true, false):
		if (node as TextureRect).texture != null:
			icon_ok = true
			break
	check(icon_ok, "в карточке есть текстура-иконка")

	# Через время выезда лента должна стоять внутри экрана.
	await get_tree().create_timer(0.9).timeout
	check(grid.position.y < vp_height - 40.0 and grid.position.y > 0.0, "лента выехала в кадр (y=%.0f)" % grid.position.y)
	var bottom_gap: float = vp_height - (grid.position.y + grid.size.y)
	check(bottom_gap >= 0.0 and bottom_gap < 80.0, "лента прижата к нижнему краю (отступ %.0f)" % bottom_gap)
	check(first_chip.scale.x > 0.9, "первая карточка выросла до нормального размера")

	# Ленты не должны накопиться друг на друга.
	check(not layer.is_queued_for_deletion(), "лента ещё жива во время показа")
	layer.call("_close")
	await get_tree().create_timer(0.5).timeout
	check(not is_instance_valid(layer) or layer.is_queued_for_deletion(), "лента закрывается")

	# --- 2b. Много наград: показ страницами ---------------------------------
	var many: Array = []
	for i in range(30):
		many.append({
			"icon": load("res://Assets/Icons/card_buy_what_2.png"),
			"amount": "+20",
			"caption": "Карта %d" % (i + 1),
			"accent": Color("ffb15e"),
		})
	var paged: CanvasLayer = reveal_script.call("show_items", many, "Наград много")
	await get_tree().process_frame
	await get_tree().process_frame
	var pages: int = int(paged.get("_pages"))
	var per_page: int = int(paged.get("_per_page"))
	check(pages > 1, "30 наград не влезают на один экран — показ страницами: %d страниц" % pages)
	check(per_page > 0 and per_page < 30, "на странице меньше 30 карточек: %d" % per_page)
	var paged_root: Control = paged.get_node_or_null("RewardRevealRoot")
	var paged_grid: GridContainer = null
	for child in paged_root.get_children():
		if child is GridContainer:
			paged_grid = child
	check(paged_grid != null and paged_grid.get_child_count() == per_page,
		"на первой странице ровно столько карточек, сколько влезает")
	var counter: Label = paged_root.get_node_or_null("PageCounter") as Label
	check(counter != null and counter.text == "1/%d" % pages, "счётчик страниц показывает «1/%d»: %s"
		% [pages, counter.text if counter != null else "нет"])
	# Дожидаемся смены страницы: лента стояла, погасла — и пришла следующая.
	var advanced := false
	for i in range(600):
		await get_tree().process_frame
		if int(paged.get("_page")) > 0:
			advanced = true
			break
	check(advanced, "после первой страницы показана следующая")
	check(counter != null and counter.text == "2/%d" % pages, "счётчик переключился на «2/%d»" % pages)
	var last_page_count: int = 30 - (pages - 1) * per_page
	check(last_page_count == 30 - (pages - 1) * per_page and last_page_count > 0, "остаток на последней странице: %d" % last_page_count)
	paged.call("_close")
	await get_tree().create_timer(0.5).timeout

	# --- 2c. Иконки всех карт на месте -------------------------------------
	var dialog_for_icons: Node = load(DIALOG_PATH).new()
	dialog_for_icons.set("_is_ru", true)
	var missing_towers: Array = []
	for i in range(1, 21):
		if dialog_for_icons.call("_tower_icon", i) == null:
			missing_towers.append(i)
	check(missing_towers.is_empty(), "иконка есть у каждой из 20 башен: %s" % str(missing_towers))
	var missing_spells: Array = []
	for i in range(1, 26):
		if SpellCatalog.get_spell_icon("spell_%d" % i) == null:
			missing_spells.append(i)
	check(missing_spells.is_empty(), "иконка есть у каждого из 25 заклинаний: %s" % str(missing_spells))
	var big_cards := {}
	for i in range(1, 21):
		big_cards["Turret_%dT1" % i] = 20
	for i in range(1, 26):
		big_cards["spell_%d" % i] = 20
	var reward_items: Array = dialog_for_icons.call("_card_reward_items", big_cards)
	check(reward_items.size() == 45, "на каждую карту — своя карточка: %d" % reward_items.size())
	var captions: Dictionary = {}
	for entry in reward_items:
		captions[str(entry.get("caption", ""))] = int(captions.get(str(entry.get("caption", "")), 0)) + 1
	check(captions.size() == 45, "подписи карточек различаются: %d" % captions.size())
	check(int(reward_items[0].get("amount", "0").trim_prefix("+")) == 20, "у карточки видно количество: %s" % reward_items[0].get("amount"))
	dialog_for_icons.free()

	# --- 3. Диалог больше не печатает награду текстом -----------------------
	var dialog_src: String = FileAccess.get_file_as_string(DIALOG_PATH)
	check(not dialog_src.contains("_rewards_lbl"), "в диалоге нет текстового списка наград")
	check(dialog_src.contains("RewardReveal"), "диалог вызывает ленту наград")

	# Вернуть исходные данные карт, чтобы тест не влиял на сохранение.
	DataManager.tower_data["Turret_1T1"]["cards"] = tower_before
	DataManager.tower_data["Turret_20T1"]["cards"] = last_tower_before
	DataManager.spell_data["spell_1"]["cards"] = spell1_before
	DataManager.spell_data["spell_25"]["cards"] = spell25_before

	print("REWARD_REVEAL_TESTS ", "PASS" if errors == 0 else "FAIL")
	get_tree().quit(0 if errors == 0 else 1)
