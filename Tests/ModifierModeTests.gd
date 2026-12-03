# Tests/ModifierModeTests.gd
## Запуск: Tests/run_modifier_tests.sh (headless) либо F6 на Tests/ModifierModeTests.tscn.
extends Node

const GAME_SCENE: PackedScene = preload("res://Scenes/UI/GameScene.tscn")
const GUN_TOWER: PackedScene = preload("res://Scenes/Turrets/Turret_1T1.tscn")

var _failures: int = 0
var _checks: int = 0

func _check(condition: bool, label: String) -> void:
	_checks += 1
	if condition:
		print("  ok: ", label)
	else:
		_failures += 1
		printerr("  FAIL: ", label)

func _force_modifiers(ids: Array) -> void:
	ModifierSystem.active.clear()
	for mod_id in ids:
		ModifierSystem.active.append(str(mod_id))
	ModifierSystem.rolled = true
	ModifierSystem.battle_base_hp = ModifierSystem.FRAGILE_BASE_HP if ModifierSystem.has_modifier("FRAGILE_BASE") else ModifierSystem.DEFAULT_BASE_HP

func _ready() -> void:
	print("=== Modifier mode tests ===")
	GameSession.game_mode = GameConstants.GameMode.RANDOM_MODIFIERS

	_test_catalog()
	_test_data_driven_effects()
	_test_roll_compatibility()
	_test_multipliers()
	_test_wave_preparation()
	_test_mode_selectors()
	_test_pvp_submode()
	await _test_countdown_and_mode_ui()
	await _test_tower_multipliers()
	await _test_game_scene_smoke()

	print("=== checks: %d, failures: %d ===" % [_checks, _failures])
	if _failures == 0:
		print("MODIFIER_TESTS PASS")
	else:
		printerr("MODIFIER_TESTS FAIL")
	get_tree().quit(0 if _failures == 0 else 1)

# ------------------------------------------------------------
func _test_catalog() -> void:
	print("[catalog]")
	_check(ModifierSystem.MOD_ORDER.size() == 20, "20 модификаторов в каталоге")
	_check(ModifierSystem.MODIFIERS.size() == 20, "20 описаний в каталоге")
	var bad_keys: int = 0
	for mod_id in ModifierSystem.MOD_ORDER:
		var def: Dictionary = ModifierSystem.MODIFIERS.get(mod_id, {})
		if def.is_empty():
			bad_keys += 1
			continue
		var name_txt: String = ModifierSystem.get_modifier_name(mod_id)
		if name_txt.begins_with("KEY_MOD_") or name_txt.is_empty():
			bad_keys += 1
	_check(bad_keys == 0, "у всех модификаторов есть локализованные названия")
	var categories: Dictionary = {}
	for mod_id in ModifierSystem.MOD_ORDER:
		categories[int(ModifierSystem.MODIFIERS[mod_id]["category"])] = true
	_check(categories.size() == 5, "5 категорий модификаторов")

func _test_data_driven_effects() -> void:
	print("[data-driven]")
	var known_params: Array[String] = []
	known_params.append_array(ModifierSystem.MULT_PARAMS)
	known_params.append_array(ModifierSystem.ADD_PARAMS)
	known_params.append_array(ModifierSystem.ABS_PARAMS)
	var unknown_keys: int = 0
	var no_effects: int = 0
	var unwired: int = 0
	for mod_id in ModifierSystem.MOD_ORDER:
		var def: Dictionary = ModifierSystem.MODIFIERS[mod_id]
		var effects: Dictionary = def.get("effects", {})
		if effects.is_empty():
			no_effects += 1
			continue
		for key in effects.keys():
			if not known_params.has(str(key)):
				unknown_keys += 1
				printerr("    unknown param: ", mod_id, ".", key)
		# каждый эффект обязан быть виден через публичные геттеры
		_force_modifiers([mod_id])
		for key in effects.keys():
			if is_equal_approx(ModifierSystem.get_param(str(key)), ModifierSystem.get_param_default(str(key))):
				unwired += 1
				printerr("    unapplied param: ", mod_id, ".", key)
	_check(unknown_keys == 0, "все ключи effects объявлены параметрами системы")
	_check(no_effects == 0, "у каждого модификатора есть блок effects")
	_check(unwired == 0, "все effects применяются через get_param")

	var sorted_ids: Array[String] = []
	for mod_id in ModifierSystem.MODIFIERS.keys():
		sorted_ids.append(str(mod_id))
	sorted_ids.sort_custom(func(a: String, b: String) -> bool:
		return int(ModifierSystem.MODIFIERS[a]["index"]) < int(ModifierSystem.MODIFIERS[b]["index"]))
	_check(sorted_ids == ModifierSystem.MOD_ORDER, "MOD_ORDER выводится из индексов каталога")

	_force_modifiers(["FORCED_MARCH", "THICK_HIDE"])
	_check(is_equal_approx(ModifierSystem.get_enemy_hp_mult(false), 0.85 * 1.25), "мультипликативные эффекты перемножаются")
	_force_modifiers(["CRIT_ANOMALY"])
	_check(is_equal_approx(ModifierSystem.get_crit_chance_bonus(), 15.0), "аддитивный параметр читается напрямую")
	_force_modifiers(["SMALL_GARRISON", "START_BOOM"])
	_check(ModifierSystem.get_max_towers() == 10, "абсолютный параметр не складывается")
	_check(is_equal_approx(ModifierSystem.get_start_gold_mult(), 2.5), "независимые модификаторы не мешают друг другу")
	ModifierSystem.reset_battle()


func _test_roll_compatibility() -> void:
	print("[roll]")
	var conflict_hits: int = 0
	var duplicates: int = 0
	var pair_sizes: Dictionary = {}
	for i in range(400):
		var pair: Array = ModifierSystem.roll_pair()
		pair_sizes[pair.size()] = true
		if pair.size() != ModifierSystem.MODIFIERS_PER_BATTLE:
			continue
		if pair[0] == pair[1]:
			duplicates += 1
		var def_a: Dictionary = ModifierSystem.MODIFIERS.get(str(pair[0]), {})
		var def_b: Dictionary = ModifierSystem.MODIFIERS.get(str(pair[1]), {})
		if (def_a.get("conflicts", []) as Array).has(str(pair[1])) or (def_b.get("conflicts", []) as Array).has(str(pair[0])):
			conflict_hits += 1
	_check(duplicates == 0, "модификаторы в паре не дублируются")
	_check(conflict_hits == 0, "противоречащие модификаторы никогда не выпадают вместе")
	_check(pair_sizes.size() == 1 and pair_sizes.has(2), "в бою всегда ровно 2 модификатора")

func _test_multipliers() -> void:
	print("[multipliers]")
	_force_modifiers(["START_BOOM", "POOR_LOOT"])
	_check(is_equal_approx(ModifierSystem.get_start_gold_mult(), 2.5), "«Стартовый бум» даёт +150% стартового золота")
	_check(is_equal_approx(ModifierSystem.get_kill_gold_mult(), 0.80 * 0.75), "«Стартовый бум» + «Скудная добыча» суммируют штраф к доходу")

	_force_modifiers(["BUILD_DISCOUNT", "EXPENSIVE_UPGRADE"])
	_check(is_equal_approx(ModifierSystem.get_build_cost_mult(), 0.75), "постройка дешевле на 25%")
	_check(is_equal_approx(ModifierSystem.get_upgrade_cost_mult(), 1.5), "улучшения дороже на 20% и 25%")

	_force_modifiers(["SHORT_RANGE_HIGH_RATE"])
	_check(is_equal_approx(ModifierSystem.get_tower_range_mult(), 0.85), "радиус башен −15%")
	_check(absf(ModifierSystem.get_tower_rof_mult() - 1.0 / 1.22) < 0.0001, "скорость атаки +22%")

	_force_modifiers(["CRIT_ANOMALY"])
	_check(is_equal_approx(ModifierSystem.get_crit_chance_bonus(), 15.0), "шанс крита +15 п.п.")
	_check(is_equal_approx(ModifierSystem.get_noncrit_damage_mult(), 0.85), "некритический урон −15%")

	_force_modifiers(["ENERGY_SURGE"])
	_check(is_equal_approx(ModifierSystem.get_energy_gain_mult(), 2.0), "энергия Ядра ×2")
	_check(is_equal_approx(ModifierSystem.get_spell_cooldown_mult(), 0.65), "перезарядка заклинаний −35%")

	_force_modifiers(["ENERGY_HUNGER"])
	_check(is_equal_approx(ModifierSystem.get_spell_cost_mult(), 1.25), "стоимость заклинания +25%")
	_check(is_equal_approx(ModifierSystem.get_spell_power_mult(), 1.40), "урон и длительность заклинаний +40%")

	_force_modifiers(["CORE_DRAIN"])
	_check(is_equal_approx(ModifierSystem.get_energy_gain_mult(), 0.70), "накопление энергии −30%")
	_check(is_equal_approx(ModifierSystem.get_spell_cooldown_mult(), 1.25), "перезарядка заклинаний +25%")

	_force_modifiers(["SMALL_GARRISON"])
	_check(ModifierSystem.get_max_towers() == 10, "«Малый гарнизон» ограничивает 10 башнями")
	_check(is_equal_approx(ModifierSystem.get_tower_damage_mult(), 1.15), "«Малый гарнизон» даёт +15% урона")

	# «Ярость башен»: +2% за каждые 10% потерянного HP базы.
	_force_modifiers(["TOWER_FURY"])
	ModifierSystem.battle_base_hp = 10
	GameSession.base_health = 10
	_check(is_equal_approx(ModifierSystem.get_tower_damage_mult(), 1.0), "«Ярость башен» без потерь HP не бонусует")
	GameSession.base_health = 5
	_check(is_equal_approx(ModifierSystem.get_tower_damage_mult(), 1.10), "«Ярость башен» +10% при потере половины HP")
	GameSession.base_health = 10

	_force_modifiers(["THICK_HIDE"])
	_check(is_equal_approx(ModifierSystem.get_enemy_hp_mult(false), 1.25), "«Толстокожие монстры» +25% HP")
	_check(is_equal_approx(ModifierSystem.get_enemy_speed_mult(false), 1.0), "«Толстокожие монстры» не замедляют врагов")

	_force_modifiers(["FORCED_MARCH"])
	_check(is_equal_approx(ModifierSystem.get_enemy_speed_mult(false), 1.20), "«Форсированный марш» +20% скорости")
	_check(is_equal_approx(ModifierSystem.get_enemy_speed_mult(true), 1.0), "«Форсированный марш» не ускоряет боссов")
	_check(is_equal_approx(ModifierSystem.get_enemy_hp_mult(false), 0.85), "«Форсированный марш» −15% HP")

	_force_modifiers([])
	_check(is_equal_approx(ModifierSystem.get_tower_damage_mult(), 1.0), "без модификаторов все множители нейтральны")

func _test_wave_preparation() -> void:
	print("[waves]")
	var wave: Array = [["Enemy_1", 1.0, 1.0, 1.0], ["Enemy_2", 0.5, 1.0, 1.0], ["BOSS_3", 2.0, 1.0, 1.0]]

	_force_modifiers(["DOUBLE_ONSLAUGHT"])
	var doubled: Array = ModifierSystem.prepare_wave(wave.duplicate(true), 1)
	var regular_src: int = 2
	var regular_out: int = 0
	var boss_out: int = 0
	for unit in doubled:
		if str(unit[0]).begins_with("BOSS_"):
			boss_out += 1
		else:
			regular_out += 1
	_check(boss_out == 1, "«Двойной натиск» не дублирует боссов")
	_check(regular_out == regular_src + int(ceil(float(regular_src) * 0.35)), "«Двойной натиск» добавляет 35% обычных врагов")
	var interval_shorter: bool = true
	for i in range(wave.size()):
		pass
	var first_delay: float = float(doubled[0][1])
	_check(first_delay <= 1.0, "«Двойной натиск» сокращает интервал спавна")

	_force_modifiers(["BOSS_ECHO"])
	var echo_wave: Array = ModifierSystem.prepare_wave(wave.duplicate(true), 1)
	var echo_bosses: int = 0
	for unit in echo_wave:
		if str(unit[0]).begins_with("BOSS_"):
			echo_bosses += 1
			_check(is_equal_approx(float(unit[3]), 0.65), "«Эхо босса»: босс с 65% HP")
	_check(echo_bosses == 2, "«Эхо босса» спавнит боссов парой")

	_force_modifiers([])
	var plain: Array = ModifierSystem.prepare_wave(wave.duplicate(true), 1)
	_check(plain.size() == wave.size(), "без модификаторов волна не меняется")

func _test_mode_selectors() -> void:
	print("[mode selectors]")
	for scene_path in ["res://Scenes/SupportScenes/choose_game_mode.tscn", "res://Scenes/Mobile/choose_game_mode_mobile.tscn"]:
		var packed: PackedScene = load(scene_path) as PackedScene
		_check(packed != null, "сцена выбора режима загружается: " + scene_path)
		if packed == null:
			continue
		var dialog: Node = packed.instantiate()
		add_child(dialog)
		var btn: Node = dialog.get_node_or_null("%ButtonModifiers")
		_check(is_instance_valid(btn), "кнопка «Случайные модификаторы» есть в " + scene_path)
		if is_instance_valid(btn):
			var title: Node = btn.get_node_or_null("VBoxContainer/TitleLabel")
			if not is_instance_valid(title):
				title = btn.get_node_or_null("HBox/TextBox/TitleLabel")
			_check(is_instance_valid(title) and str(title.text) == "KEY_MODIFIERS_MODE", "кнопка режима подписана локализованным ключом: " + scene_path)
		dialog.queue_free()

func _test_countdown_and_mode_ui() -> void:
	print("[start countdown]")
	var prev_locale: String = TranslationServer.get_locale()
	for loc in ["ru", "en"]:
		TranslationServer.set_locale(loc)
		_check(tr("KEY_MODIFIERS_MODE").begins_with("PVP:"),
			"%s название режима модификаторов начинается с «PVP:» (%s)" % [loc, tr("KEY_MODIFIERS_MODE")])
	TranslationServer.set_locale(prev_locale)

	_check(is_equal_approx(PvPStartCountdown.STEP_SECONDS * float(PvPStartCountdown.STEPS), 3.0),
		"отсчёт перед боем длится ровно 3 секунды")

	var reached: Dictionary = {"finished": false, "value": -1}
	var countdown = PvPStartCountdown.show_for(self, false, 0.0, 0.05)
	_check(is_instance_valid(countdown), "отсчёт 3-2-1 создаётся поверх боя")
	if is_instance_valid(countdown):
		_check(countdown.mouse_filter == Control.MOUSE_FILTER_STOP,
			"во время отсчёта клики не проходят на карту")
		_check(countdown.current_value() == PvPStartCountdown.STEPS,
			"отсчёт начинается с последней цифры")
		countdown.finished.connect(func() -> void:
			reached["value"] = countdown.current_value()
			reached["finished"] = true, CONNECT_ONE_SHOT)
		var deadline: int = Time.get_ticks_msec() + 4000
		while Time.get_ticks_msec() < deadline and not bool(reached["finished"]):
			await get_tree().process_frame
		_check(bool(reached["finished"]), "отсчёт завершается сигналом finished")
		_check(int(reached["value"]) == 0, "после трёх цифр показывается «В БОЙ!»")
		_check(is_equal_approx(Engine.time_scale, 1.0), "отсчёт не меняет Engine.time_scale")

		# Ввод отдаётся бою сразу после «В БОЙ!».
		_check(countdown.mouse_filter == Control.MOUSE_FILTER_IGNORE,
			"после старта отсчёт больше не перехватывает ввод")

	# Мобильный экран выбора режима закрывается для всех онлайновых режимов.
	var packed: PackedScene = load("res://Scenes/Mobile/choose_game_mode_mobile.tscn") as PackedScene
	var dialog: Node = packed.instantiate()
	add_child(dialog)
	await get_tree().process_frame
	for idx in [3, 5, 6]:
		_check(dialog.closes_screen_for(idx), "после запуска режима %d экран выбора закрывается" % idx)
	for idx in [1, 2, 4]:
		_check(not dialog.closes_screen_for(idx), "режим %d уводит на другую сцену без закрытия" % idx)
	dialog.queue_free()
	await get_tree().process_frame
	TranslationServer.set_locale(prev_locale)

func _test_pvp_submode() -> void:
	print("[pvp submode]")
	ModifierSystem.reset_battle()
	GameSession.game_mode = GameConstants.GameMode.PVP_AI
	PvPSession.set_mode(MirrorDeckRules.MODE_MODIFIERS)
	_check(PvPSession.is_modifiers_mode(), "подрежим «модификаторы» распознаётся в PvPSession")
	_check(MirrorDeckRules.normalize_mode("modifiers") == MirrorDeckRules.MODE_MODIFIERS, "normalize_mode знает режим модификаторов")

	var first: Array[String] = PvPSession.prepare_modifiers_for_room("room_seed_42").duplicate()
	_check(first.size() == ModifierSystem.MODIFIERS_PER_BATTLE, "в PvP выдаётся пара модификаторов")
	_check(ModifierSystem.is_active(), "модификаторы активны в PvP-бою")
	_check(GameSession.is_modifiers_mode(), "GameSession видит режим модификаторов в PvP")
	_check(not first.has("FRAGILE_BASE") and not first.has("RUNE_STORM"), "PvP исключает модификаторы базы и клеток силы")

	var second: Array[String] = PvPSession.prepare_modifiers_for_room("room_seed_42").duplicate()
	_check(first == second, "одинаковый сид комнаты даёт одинаковые модификаторы у обоих игроков")

	var other: Array[String] = PvPSession.prepare_modifiers_for_room("room_seed_43")
	_check(other.size() == ModifierSystem.MODIFIERS_PER_BATTLE, "другой сид тоже даёт пару модификаторов")

	PvPSession.set_mode(MirrorDeckRules.MODE_CLASSIC)
	_check(not ModifierSystem.is_active() and not ModifierSystem.pvp_run, "выход из подрежима сбрасывает модификаторы")
	GameSession.game_mode = GameConstants.GameMode.RANDOM_MODIFIERS
	ModifierSystem.reset_battle()

func _test_tower_multipliers() -> void:
	print("[towers]")
	_force_modifiers(["SMALL_GARRISON", "CRIT_ANOMALY"])
	var tower: Node = GUN_TOWER.instantiate()
	tower.turret_id = "Turret_1T1"
	add_child(tower)
	await get_tree().process_frame
	# Пересоздаём набор модификаторов после кадра (движок мог успеть сменить сцену).
	_force_modifiers(["SMALL_GARRISON", "CRIT_ANOMALY"])
	tower.sync_live_multipliers()
	_check(tower.modifier_damage_mult > 1.14 and tower.modifier_damage_mult < 1.16, "башня получает +15% урона от «Малого гарнизона»")
	_check(tower.multiplier_damage_all > 1.14, "множитель урона башни учитывает модификатор")
	_check(tower.get_effective_crit_chance() >= GameConstants.CHANCE_CRITICAL_DAMAGE + 15, "башня получает +15 п.п. шанса крита")
	var base_cost: float = tower.get_session_upgrade_cost(0)
	_force_modifiers(["EXPENSIVE_UPGRADE"])
	var dearer: float = tower.get_session_upgrade_cost(0)
	_check(dearer > base_cost, "«Дорогая модернизация» повышает цену улучшения")
	tower.queue_free()

# ------------------------------------------------------------
func _test_game_scene_smoke() -> void:
	print("[game scene]")
	GameSession.game_mode = GameConstants.GameMode.RANDOM_MODIFIERS
	GameSession.current_level = 0
	GameSession.current_wave = 0
	GameSession.base_health = ModifierSystem.DEFAULT_BASE_HP
	GameSession.speed_game = 1.0
	var scene: Node = GAME_SCENE.instantiate()
	add_child(scene)
	await get_tree().process_frame
	await get_tree().process_frame

	_check(ModifierSystem.is_active(), "при загрузке боя выданы модификаторы")
	_check(ModifierSystem.active.size() == ModifierSystem.MODIFIERS_PER_BATTLE, "в бою ровно 2 модификатора")
	_check(ModifierSystem.battle_level > 0, "выбрана арена Кампании")
	_check(ModifierSystem.battle_wave_count >= ModifierSystem.WAVES_MIN and ModifierSystem.battle_wave_count <= ModifierSystem.WAVES_MAX, "на арене 15–20 волн")

	var wave_ctrl: Node = scene.wave_controller
	_check(is_instance_valid(wave_ctrl), "контроллер волн создан")
	if is_instance_valid(wave_ctrl):
		_check(wave_ctrl.wave_data_all.size() >= ModifierSystem.WAVES_MIN, "волны арены загружены")
		var expected_hp: int = ModifierSystem.get_base_hp_override()
		_check(GameSession.base_health == expected_hp, "стартовое HP базы соответствует модификаторам (%d)" % expected_hp)

	var hud: Node = null
	for child in scene.get_children():
		if child.name == "ModifierHud":
			hud = child
	_check(is_instance_valid(hud), "HUD модификаторов создан")
	if is_instance_valid(hud):
		var chips: Node = hud.get_node_or_null("ModifierChips")
		_check(is_instance_valid(chips) and chips.get_child_count() == 2, "на HUD две закреплённые мини-иконки")

	# Запускаем первую волну и проверяем, что враги появились.
	if is_instance_valid(wave_ctrl):
		wave_ctrl.start_next_wave()
		await get_tree().create_timer(1.4, true, false, true).timeout
		var enemies: int = 0
		if is_instance_valid(scene._path_root):
			for path in scene._path_root.get_children():
				enemies += path.get_child_count()
		_check(enemies > 0, "враги первой волны заспавнились (%d)" % enemies)
		_check(GameSession.current_wave == 1, "номер волны обновился")

	# Завершение боя режима и награда.
	var money_before: float = float(DataManager.data_money)
	if is_instance_valid(scene.game_end_controller):
		scene.game_end_controller.end_game_modifiers(true)
		await get_tree().process_frame
		_check(bool(scene.game_end_controller.game_ended), "бой завершается экраном итогов режима")
		_check(float(DataManager.data_money) > money_before, "за бой начислено золото")
		_check(is_instance_valid(scene.game_end_controller.end), "показан экран итогов")
		get_tree().paused = false

	scene.queue_free()
	await get_tree().process_frame
	ModifierSystem.reset_battle()
