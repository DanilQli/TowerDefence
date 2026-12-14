## ResultService — общая логика финала боя для ПК и мобильного GameEndController.
## Устраняет форк: расчёт наград, звёзд, прогресса, сундуков и переходов
## живёт здесь; контроллеры остаются тонкими UI-слоями (сцены, шрифты, анимации).
extends RefCounted

var main_scene: Node = null
var stars_earned: int = 0
var pending_card_counts: Array = []
var pending_chest_item_id: int = GameConstants.BATTLE_CHEST_ITEM_ID

func initialize(scene: Node) -> void:
	main_scene = scene

# ---------------------------------------------------------------- чистые правила

## Звёзды по оставшемуся здоровью: ≥9 → 3, ≥6 → 2, ≥1 → 1, иначе 0.
static func stars_from_health(health: int) -> int:
	if health >= 9:
		return 3
	if health >= 6:
		return 2
	if health >= 1:
		return 1
	return 0

## Следующий уровень кампании, если для него есть волны; иначе 0.
func next_campaign_level(from_level: int) -> int:
	var next_level: int = from_level + 1
	if next_level < 1 or next_level > GameConstants.CAMPAIGN_TOTAL_LEVELS:
		return 0
	var waves: Variant = DataManager.data_wave.get("level_%d" % next_level, [])
	if not (waves is Array) or (waves as Array).is_empty():
		return 0
	return next_level

## Лучший счёт: обновляем при любом финале уровня (победа или поражение) —
## иначе после поражения на экране результата остаётся «Лучший счёт: 0».
func update_best_score(score: int) -> void:
	if score > ResourceManager.best_score:
		ResourceManager.best_score = score
		DataManager.best_score_changed.emit()
		DataManager.data["SettingsGame"]["best_score"] = score

# ---------------------------------------------------------------- задачи

func tasks() -> void:
	TasksManager.finish_battle(GameSession.base_health > 0)
	TasksManager.win_several_times.pop_at(0)
	if GameSession.base_health == 1:
		TasksManager.record_task(11)
		TasksManager.win_one_hp_count += 1
		TasksManager.win_several_times.append(1)
	elif GameSession.base_health <= 0:
		TasksManager.win_several_times.append(0)
	else:
		TasksManager.record_task(11)
		TasksManager.win_several_times.append(1)
	TasksManager.count_end_game += 1
	DataManager.write_mastery()
	TasksManager.check_tasks_in_game_session()

func count_built_player_towers() -> int:
	var count := 0
	for bucket in ResourceManager.list_turret:
		if bucket is Array:
			for t in bucket:
				if is_instance_valid(t) and not AudioManager.to_bool(t.get("is_opponent")) and not AudioManager.to_bool(t.get("_is_ai_tower")) and not AudioManager.to_bool(t.get("is_phantom_clone")):
					count += 1
	return count

# ---------------------------------------------------------------- финал: расчёт + начисления

## Кампания: расчёт, задачи, снимки попытки, лучший счёт, начисления,
## сохранение и профиль. Возвращает ctx для UI-слоя.
func begin_campaign() -> Dictionary:
	var score: int = int(GameSession.current_game_score)
	var health: int = int(GameSession.base_health)
	var level_num: int = maxi(1, int(GameSession.current_level))
	DataManager.ensure_campaign_capacity(maxi(GameConstants.CAMPAIGN_TOTAL_LEVELS, level_num))
	var prev_max_stars: int = DataManager.get_level_max_stars(level_num)
	var was_completed: bool = bool(DataManager.level_option[level_num - 1])
	var is_win: bool = health > 0
	var is_first_clear_win: bool = is_win and (not was_completed)

	if is_first_clear_win:
		TasksManager.count_end_game_company += 1
		tasks()
		DataManager.clear_campaign_attempt_snapshot()
	else:
		DataManager.discard_campaign_attempt_progress()

	stars_earned = stars_from_health(health)

	var gold_info: Dictionary = RewardFormulas.get_campaign_gold_reward(level_num, stars_earned, 1 if was_completed else 0, score, is_win)
	var base_gold: int = int(gold_info.get("base_gold", 0)) if is_first_clear_win else 0
	var money_dop: int = int(gold_info.get("star_bonus", 0)) if is_first_clear_win else 0
	var total_money: int = (base_gold + money_dop) if is_first_clear_win else 0

	pending_card_counts = RewardFormulas.get_campaign_card_rewards(level_num, stars_earned, is_first_clear_win)
	pending_chest_item_id = RewardFormulas.get_campaign_chest_item_id(level_num, stars_earned)

	update_best_score(score)

	var diamonds_earned := 0
	if is_first_clear_win:
		if total_money > 0:
			DataManager.add_data_money(total_money)
			DataManager.data["Resources"]["money"] = DataManager.data_money
		diamonds_earned = DataManager.grant_campaign_diamonds(level_num)
		persist_campaign_result(level_num, stars_earned, true)
		if ProfileManager:
			ProfileManager.record_battle_result(
				GameConstants.GameMode.CAMPAIGN,
				is_win,
				int(GameSession.current_wave),
				int(TasksManager.battle_damage),
				int(GameSession.session_enemies_killed),
				count_built_player_towers(),
				{"new_stars": maxi(0, stars_earned - prev_max_stars)}
			)
	elif is_win:
		# Повторное прохождение: звёзды растут, монеты не выдаются, прогресс сохраняем.
		persist_campaign_result(level_num, stars_earned, true)
	else:
		# Поражение: снимок попытки сбрасываем на диск и сообщаем облаку.
		persist_campaign_result(level_num, 0, false)

	GameSession.current_game_score = 0
	return {
		"score": score, "health": health, "level_num": level_num,
		"prev_max_stars": prev_max_stars, "was_completed": was_completed,
		"is_win": is_win, "is_first_clear_win": is_first_clear_win,
		"base_gold": base_gold, "money_dop": money_dop, "total_money": total_money,
		"diamonds_earned": diamonds_earned, "stars_earned": stars_earned,
	}

## Песочница: золото = score/20, карты/сундук по пройденным волнам.
func begin_sandbox() -> Dictionary:
	var score: int = int(GameSession.current_game_score)
	update_best_score(score)

	var is_win: bool = GameSession.base_health > 0
	var waves_cleared: int = RewardFormulas.get_sandbox_waves_cleared(int(GameSession.current_wave), is_win)
	var earned_coins: int = int(score / 20.0)
	pending_card_counts = RewardFormulas.get_sandbox_card_rewards(waves_cleared)
	pending_chest_item_id = RewardFormulas.get_sandbox_chest_item_id(waves_cleared)

	DataManager.add_data_money(earned_coins)
	DataManager.data["Resources"]["money"] = DataManager.data_money
	DataManager.write_file()
	if ProfileManager:
		ProfileManager.record_battle_result(
			GameConstants.GameMode.SANDBOX,
			is_win,
			waves_cleared,
			int(TasksManager.battle_damage),
			int(GameSession.session_enemies_killed),
			count_built_player_towers()
		)

	stars_earned = 0 if not is_win else 1
	GameSession.current_game_score = 0
	return {
		"score": score, "is_win": is_win, "waves_cleared": waves_cleared,
		"earned_coins": earned_coins, "stars_earned": stars_earned,
	}

## Модификаторы: награда только золото и случайные карты (без алмазов и бонусных сундуков).
func begin_modifiers(win_by_waves: bool = true) -> Dictionary:
	var score: int = int(GameSession.current_game_score)
	update_best_score(score)

	var is_win: bool = win_by_waves and GameSession.base_health > 0
	var waves_cleared: int = RewardFormulas.get_sandbox_waves_cleared(int(GameSession.current_wave), is_win)
	var earned_coins: int = RewardFormulas.get_modifiers_gold_reward(score, waves_cleared, is_win)
	pending_card_counts = RewardFormulas.get_modifiers_card_rewards(waves_cleared)
	pending_chest_item_id = GameConstants.BATTLE_CHEST_ITEM_ID

	DataManager.add_data_money(earned_coins)
	DataManager.data["Resources"]["money"] = DataManager.data_money
	DataManager.write_file()
	if ProfileManager:
		ProfileManager.record_battle_result(
			GameConstants.GameMode.RANDOM_MODIFIERS,
			is_win,
			waves_cleared,
			int(TasksManager.battle_damage),
			int(GameSession.session_enemies_killed),
			count_built_player_towers()
		)

	stars_earned = 0 if not is_win else 1
	GameSession.current_game_score = 0
	return {
		"score": score, "is_win": is_win, "waves_cleared": waves_cleared,
		"earned_coins": earned_coins, "stars_earned": stars_earned,
	}

# ---------------------------------------------------------------- сохранение / облако

## Прогресс кампании на диск: звёзды, снимок попытки, облачная синхронизация.
func persist_campaign_result(level_num: int, stars: int, is_win: bool) -> void:
	if is_win:
		DataManager.record_campaign_level_result(level_num, stars)
		DataManager.clear_campaign_attempt_snapshot()
	else:
		DataManager.discard_campaign_attempt_progress()
	DataManager.write_file()
	flush_cloud_progress()

## Результат кампании должен уйти в облако, а не ждать следующего такта.
func flush_cloud_progress() -> void:
	ProgressSync.flush_now()

func sync_profile_after_battle() -> void:
	if ProfileManager:
		await ProfileManager.sync_profile_to_cloud()

# ---------------------------------------------------------------- сундук

func resolve_card_counts() -> Array:
	if not pending_card_counts.is_empty():
		return pending_card_counts
	if GameSession.game_mode == GameConstants.GameMode.CAMPAIGN:
		return [0, 0, 0, 0]
	return GameConstants.POST_BATTLE_REWARDS.get(stars_earned, [1, 0, 0, 0])

func total_cards(card_counts: Array) -> int:
	var total := 0
	for c in card_counts:
		total += maxi(0, int(c))
	return total

func chest_item_id_for_open() -> int:
	if DataManager.TYPE_ITEMS.has(pending_chest_item_id):
		return pending_chest_item_id
	return GameConstants.BATTLE_CHEST_ITEM_ID

## Случайные пары карт без нулевых стеков.
func build_box_card(card_counts: Array) -> Array:
	var box_card = RewardFormulas.get_random_card_pairs(card_counts)
	var i := 0
	while i < box_card.size():
		if box_card[i][1] == 0:
			box_card.remove_at(i)
		else:
			i += 1
	return box_card

## Добавить карты в инвентарь игрока.
func grant_chest_cards(box_card: Array, chest_item_id: int) -> void:
	DataManager.TYPE_ITEMS[chest_item_id][0].call(box_card)
	DataManager.write_file()

func reset_pending() -> void:
	pending_card_counts = []
	pending_chest_item_id = GameConstants.BATTLE_CHEST_ITEM_ID

# ---------------------------------------------------------------- переходы (без смены сцены)

## Состояние перезапуска боя; смену сцены делает контроллер (ПК/мобайл).
func prepare_restart() -> void:
	GameSession.reset_battle_runtime_state()
	GameSession.current_wave = 0
	GameSession.current_game_score = 0
	GameSession.current_money_in_game_session = RewardFormulas.get_campaign_starting_money(GameSession.current_level) if GameSession.game_mode == GameConstants.GameMode.CAMPAIGN else 500.0
	GameSession.start_base_health(ModifierSystem.get_base_hp_override() if GameSession.game_mode == GameConstants.GameMode.RANDOM_MODIFIERS else 10)
	GameSession.speed_game = GameConstants.SPEED_NORMAL_GAME_SESSION
	Engine.set_time_scale(GameConstants.SPEED_NORMAL_GAME_SESSION)
	UiManager.list_open_menu_turrets = []
	get_tree_compat().paused = false

## Состояние перехода на следующий уровень кампании; смену сцены делает контроллер.
func prepare_continue(level: int) -> void:
	DataManager.ensure_campaign_capacity(maxi(GameConstants.CAMPAIGN_TOTAL_LEVELS, level))
	GameSession.reset_battle_runtime_state()
	GameSession.current_level = level
	GameSession.current_wave = 0
	GameSession.current_game_score = 0
	GameSession.current_money_in_game_session = RewardFormulas.get_campaign_starting_money(level)
	GameSession.start_base_health(10)
	GameSession.speed_game = GameConstants.SPEED_NORMAL_GAME_SESSION
	Engine.set_time_scale(GameConstants.SPEED_NORMAL_GAME_SESSION)
	UiManager.list_open_menu_turrets = []
	GameSession.game_mode = GameConstants.GameMode.CAMPAIGN
	get_tree_compat().paused = false

## RefCounted не имеет get_tree() — дерево берём через main_scene.
func get_tree_compat() -> SceneTree:
	if main_scene != null and main_scene.is_inside_tree():
		return main_scene.get_tree()
	return Engine.get_main_loop() as SceneTree

# ---------------------------------------------------------------- общие UI-хелперы

## Кнопки финала кампании: слева «Выйти», справа — действие по результату.
## Победа: «Продолжить» (следующий уровень). Проигрыш: «Повторить» (этот же).
func configure_end_buttons(modal: Node, is_win: bool, level_num: int, exit_cb: Callable, continue_cb: Callable, retry_cb: Callable) -> void:
	var row: String = "Panel/MarginContainer/VBoxContainer/HBoxContainer"
	var is_ru: bool = TranslationServer.get_locale().begins_with("ru")
	var exit_btn := modal.get_node_or_null(row + "/TextureButton_1") as BaseButton
	var action_btn := modal.get_node_or_null(row + "/TextureButton_2") as BaseButton
	if exit_btn != null:
		exit_btn.pressed.connect(exit_cb)
		set_end_button_text(exit_btn, "Выйти" if is_ru else "Exit")
	if action_btn == null:
		return
	if is_win and next_campaign_level(level_num) > 0:
		action_btn.pressed.connect(continue_cb)
		set_end_button_text(action_btn, "Продолжить" if is_ru else "Continue")
	elif is_win:
		# Кампания пройдена до конца — «продолжать» некуда, ведём на карту.
		action_btn.pressed.connect(exit_cb)
		set_end_button_text(action_btn, "Продолжить" if is_ru else "Continue")
	else:
		action_btn.pressed.connect(retry_cb)
		set_end_button_text(action_btn, "Повторить" if is_ru else "Retry")

func set_end_button_text(btn: BaseButton, text: String) -> void:
	var label := btn.get_node_or_null("Label") as Label
	if label != null:
		label.text = text
	elif btn is Button:
		(btn as Button).text = text

## Сводка активных модификаторов на экране результата.
func add_modifiers_summary_label(modal: Control, font_size: int) -> void:
	if not is_instance_valid(modal) or ModifierSystem == null or not ModifierSystem.is_active():
		return
	var vbox := modal.get_node_or_null("Panel/MarginContainer/VBoxContainer")
	if not is_instance_valid(vbox):
		return
	var lines: Array[String] = []
	for mod_id in ModifierSystem.active:
		lines.append("%s %s" % [ModifierSystem.get_symbol(mod_id), ModifierSystem.get_modifier_name(mod_id)])
	var lbl := Label.new()
	lbl.name = "ModifiersSummary"
	lbl.text = tr("KEY_MODIFIERS_RESULT_TITLE") + "\n" + ", ".join(lines)
	lbl.horizontal_alignment = HORIZONTAL_ALIGNMENT_CENTER
	lbl.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	lbl.add_theme_font_size_override("font_size", font_size)
	lbl.add_theme_color_override("font_color", Color(0.72, 0.88, 1.0, 1.0))
	vbox.add_child(lbl)
	vbox.move_child(lbl, mini(2, vbox.get_child_count() - 1))
