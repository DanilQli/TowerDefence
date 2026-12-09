## GameEndController
extends Node

const END_GAME_COMPANY_SCENE: PackedScene = preload("res://Scenes/SupportScenes/end_game_company.tscn")
const END_GAME_SCENE: PackedScene = preload("res://Scenes/SupportScenes/EndGame.tscn")
const BUY_BOX_OPEN_SCENE: PackedScene = preload("res://Scenes/SupportScenes/buy_box_open.tscn")

var main_scene
var stars_earned := 0
var _pending_card_counts: Array = []
var _pending_chest_item_id: int = GameConstants.BATTLE_CHEST_ITEM_ID
var end
var game_ended := false

func initialize(scene):
	main_scene = scene

func _apply_end_theme_and_anim(modal: Control, is_win: bool, star_count: int = -1) -> void:
	var panel := modal.get_node_or_null("Panel") as Panel
	var title := modal.get_node_or_null("Panel/MarginContainer/VBoxContainer/Label") as Label
	var divider := modal.get_node_or_null("Panel/MarginContainer/VBoxContainer/Divider") as ColorRect

	if title:
		title.text = tr("KEY_WIN") if is_win else tr("KEY_END")
		title.add_theme_color_override(
			"font_color",
			Color(1.0, 0.87, 0.34, 1.0) if is_win else Color(1.0, 0.44, 0.48, 1.0)
		)

	if divider:
		divider.color = Color(0.95, 0.74, 0.22, 0.34) if is_win else Color(0.92, 0.32, 0.38, 0.34)

	if panel:
		var st := StyleBoxFlat.new()
		st.bg_color = Color(0.055, 0.078, 0.137, 0.97) if is_win else Color(0.085, 0.055, 0.095, 0.97)
		st.border_width_left = 2
		st.border_width_top = 3
		st.border_width_right = 2
		st.border_width_bottom = 2
		st.border_color = Color(0.95, 0.74, 0.22, 0.94) if is_win else Color(0.92, 0.32, 0.38, 0.92)
		st.set_corner_radius_all(22)
		st.shadow_color = Color(0, 0, 0, 0.62)
		st.shadow_size = 24
		st.shadow_offset = Vector2(0, 8)
		panel.add_theme_stylebox_override("panel", st)

		panel.scale = Vector2(0.90, 0.90)
		panel.modulate.a = 0.0
		var tw: Tween = modal.create_tween()
		tw.set_pause_mode(Tween.TWEEN_PAUSE_PROCESS)
		tw.set_parallel(true)
		tw.tween_property(panel, "scale", Vector2.ONE, 0.24).set_trans(Tween.TRANS_BACK).set_ease(Tween.EASE_OUT)
		tw.tween_property(panel, "modulate:a", 1.0, 0.18)

	if star_count >= 0:
		var star_box: Node = modal.get_node_or_null("Panel/MarginContainer/VBoxContainer/HBoxContainer2")
		if star_box:
			for idx in range(1, 4):
				var star_node := star_box.get_node_or_null("NinePatchRect" + str(idx)) as Control
				if not star_node:
					continue
				if idx <= star_count:
					star_node.modulate = Color(1.0, 1.0, 1.0, 0.0)
					star_node.scale = Vector2(0.25, 0.25)
					var star_pitch: float = 1.0 + float(idx - 1) * 0.08
					var stw: Tween = modal.create_tween()
					stw.set_pause_mode(Tween.TWEEN_PAUSE_PROCESS)
					stw.tween_interval(0.14 + float(idx - 1) * 0.12)
					stw.tween_callback(func() -> void: AudioManager.play_sfx("campaign_star", star_pitch))
					stw.tween_property(star_node, "modulate:a", 1.0, 0.10)
					stw.parallel().tween_property(star_node, "scale", Vector2.ONE, 0.28).set_trans(Tween.TRANS_BACK).set_ease(Tween.EASE_OUT)
				else:
					star_node.modulate = Color(0.20, 0.25, 0.36, 0.42)
					star_node.scale = Vector2(0.88, 0.88)

func end_game_company():
	if game_ended:
		return
	TowerSynthesis.cancel_pending_selection(main_scene, true)
	game_ended = true
	get_tree().paused = true

	end = END_GAME_COMPANY_SCENE.instantiate()

	var panel_root = "Panel/MarginContainer/VBoxContainer"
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

	if health >= 9:
		stars_earned = 3
	elif health >= 6:
		stars_earned = 2
	elif health >= 1:
		stars_earned = 1
	else:
		stars_earned = 0

	var gold_info: Dictionary = GameConstants.get_campaign_gold_reward(level_num, stars_earned, 1 if was_completed else 0, score, is_win)
	var base_gold: int = int(gold_info.get("base_gold", 0)) if is_first_clear_win else 0
	var money_dop: int = int(gold_info.get("star_bonus", 0)) if is_first_clear_win else 0
	var total_money: int = (base_gold + money_dop) if is_first_clear_win else 0

	_pending_card_counts = GameConstants.get_campaign_card_rewards(level_num, stars_earned, is_first_clear_win)
	_pending_chest_item_id = GameConstants.get_campaign_chest_item_id(level_num, stars_earned)

	# Лучший счёт обновляем при любом финале уровня (победа или поражение) —
	# как в песочнице и режиме модификаторов; иначе после поражения
	# на экране результата так и остаётся «Лучший счёт: 0».
	if score > ResourceManager.best_score:
		ResourceManager.best_score = score
		DataManager.data["SettingsGame"]["best_score"] = score

	end.get_node(panel_root + "/HBoxStar/Label2").text = MathUtils.format_int(money_dop)
	end.get_node(panel_root + "/HBoxScore/Label2").text = MathUtils.format_int(score)
	end.get_node(panel_root + "/HBoxCoin/Label2").text = MathUtils.format_int(base_gold)
	end.get_node(panel_root + "/HBoxScoreBest/Label2").text = MathUtils.format_int(int(ResourceManager.best_score))

	_configure_end_buttons(end, is_win, level_num)

	main_scene.get_node("UI").add_child(end)
	AudioManager.on_battle_finished(is_win)
	_apply_end_theme_and_anim(end, is_win, stars_earned)

	var diamonds_earned := 0
	if is_first_clear_win:
		if total_money > 0:
			DataManager.add_data_money(total_money)
			DataManager.data["Resources"]["money"] = DataManager.data_money
		diamonds_earned = DataManager.grant_campaign_diamonds(level_num)
		_persist_campaign_result(level_num, stars_earned, true)
		if ProfileManager:
			ProfileManager.record_battle_result(
				GameConstants.GameMode.CAMPAIGN,
				is_win,
				int(GameSession.current_wave),
				int(TasksManager.battle_damage),
				int(GameSession.session_enemies_killed),
				_count_built_player_towers(),
				{"new_stars": maxi(0, stars_earned - prev_max_stars)}
			)
	elif is_win:
		# Повторное прохождение: звёзды растут, монеты не выдаются, прогресс сохраняем.
		_persist_campaign_result(level_num, stars_earned, true)
	else:
		# Поражение: снимок попытки сбрасываем на диск и сообщаем облаку.
		_persist_campaign_result(level_num, 0, false)
	if diamonds_earned > 0:
		var gem_label := Label.new()
		gem_label.name = "DiamondReward"
		gem_label.text = tr("KEY_CAMPAIGN_DIAMOND_REWARD") % diamonds_earned
		gem_label.horizontal_alignment = HORIZONTAL_ALIGNMENT_CENTER
		gem_label.add_theme_font_size_override("font_size", Typography.D_BODY)
		gem_label.add_theme_color_override("font_color", Color(0.46, 0.90, 1.0, 1.0))
		var gem_st := StyleBoxFlat.new()
		gem_st.bg_color = Color(0.05, 0.14, 0.24, 0.92)
		gem_st.border_color = Color(0.32, 0.78, 0.98, 0.80)
		gem_st.set_border_width_all(1)
		gem_st.set_corner_radius_all(10)
		gem_st.content_margin_top = 6
		gem_st.content_margin_bottom = 6
		gem_label.add_theme_stylebox_override("normal", gem_st)
		end.get_node(panel_root).add_child(gem_label)
		end.get_node(panel_root).move_child(gem_label, 3)

	if is_first_clear_win and level_num == SpellCatalog.UNLOCK_AFTER_CAMPAIGN_LEVEL:
		var is_ru: bool = TranslationServer.get_locale().begins_with("ru")
		var sp_lbl := Label.new()
		sp_lbl.name = "SpellUnlockReward"
		sp_lbl.text = (
			"ОТКРЫТ 5-Й СЛОТ: ЗАКЛИНАНИЯ!\nПолучено: Кинетический Удар"
			if is_ru else
			"5TH SLOT UNLOCKED: SPELLS!\nUnlocked: Kinetic Strike"
		)
		sp_lbl.horizontal_alignment = HORIZONTAL_ALIGNMENT_CENTER
		sp_lbl.add_theme_font_size_override("font_size", Typography.D_BODY_SM)
		sp_lbl.add_theme_color_override("font_color", Color("edd6ff"))
		var sp_st := StyleBoxFlat.new()
		sp_st.bg_color = Color(0.13, 0.08, 0.24, 0.96)
		sp_st.border_color = Color(0.68, 0.44, 1.0, 0.95)
		sp_st.set_border_width_all(2)
		sp_st.set_corner_radius_all(12)
		sp_st.content_margin_top = 8
		sp_st.content_margin_bottom = 8
		sp_st.content_margin_left = 12
		sp_st.content_margin_right = 12
		sp_lbl.add_theme_stylebox_override("normal", sp_st)
		end.get_node(panel_root).add_child(sp_lbl)
		end.get_node(panel_root).move_child(sp_lbl, 3)

	var end_panel := end.get_node_or_null("Panel") as Control
	var end_margin := end.get_node_or_null("Panel/MarginContainer") as Control
	if end_panel != null and end_margin != null:
		var needed_h: float = maxf(520.0, end_margin.get_combined_minimum_size().y + 16.0)
		end_panel.custom_minimum_size.y = needed_h
		end_panel.offset_top = -needed_h * 0.5
		end_panel.offset_bottom = needed_h * 0.5
		end_panel.pivot_offset = Vector2(end_panel.size.x * 0.5, needed_h * 0.5)

	GameSession.current_game_score = 0

func end_game():
	if GameSession.game_mode in [GameConstants.GameMode.PVP, GameConstants.GameMode.PVP_AI]:
		return
	if game_ended:
		return
	TowerSynthesis.cancel_pending_selection(main_scene, true)
	game_ended = true
	tasks()
	get_tree().paused = true
	end = END_GAME_SCENE.instantiate()

	var score: int = int(GameSession.current_game_score)
	if score > ResourceManager.best_score:
		ResourceManager.best_score = score
		DataManager.data["SettingsGame"]["best_score"] = score

	var is_win: bool = GameSession.base_health > 0
	var waves_cleared: int = GameConstants.get_sandbox_waves_cleared(int(GameSession.current_wave), is_win)
	var earned_coins: int = int(score / 20.0)
	_pending_card_counts = GameConstants.get_sandbox_card_rewards(waves_cleared)
	_pending_chest_item_id = GameConstants.get_sandbox_chest_item_id(waves_cleared)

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
			_count_built_player_towers()
		)

	stars_earned = 0 if not is_win else 1
	end.get_node("Panel/MarginContainer/VBoxContainer/HBoxScore/Label2").text = MathUtils.format_int(score)
	end.get_node("Panel/MarginContainer/VBoxContainer/HBoxCoin/Label2").text = MathUtils.format_int(earned_coins)
	end.get_node("Panel/MarginContainer/VBoxContainer/HBoxScoreBest/Label2").text = MathUtils.format_int(int(ResourceManager.best_score))

	end.get_node("Panel/MarginContainer/VBoxContainer/HBoxContainer/TextureButton_1").pressed.connect(restart)
	end.get_node("Panel/MarginContainer/VBoxContainer/HBoxContainer/TextureButton_2").pressed.connect(exit_menu)

	main_scene.get_node("UI").add_child(end)
	AudioManager.on_battle_finished(is_win)
	_apply_end_theme_and_anim(end, is_win, -1)

	GameSession.current_game_score = 0

## Награда: только золото и случайные карты (без алмазов и бонусных сундуков).
func end_game_modifiers(win_by_waves: bool = true):
	if GameSession.game_mode in [GameConstants.GameMode.PVP, GameConstants.GameMode.PVP_AI]:
		return
	if game_ended:
		return
	TowerSynthesis.cancel_pending_selection(main_scene, true)
	game_ended = true
	tasks()
	get_tree().paused = true
	end = END_GAME_SCENE.instantiate()

	var score: int = int(GameSession.current_game_score)
	if score > ResourceManager.best_score:
		ResourceManager.best_score = score
		DataManager.data["SettingsGame"]["best_score"] = score

	var is_win: bool = win_by_waves and GameSession.base_health > 0
	var waves_cleared: int = GameConstants.get_sandbox_waves_cleared(int(GameSession.current_wave), is_win)
	var earned_coins: int = GameConstants.get_modifiers_gold_reward(score, waves_cleared, is_win)
	_pending_card_counts = GameConstants.get_modifiers_card_rewards(waves_cleared)
	_pending_chest_item_id = GameConstants.BATTLE_CHEST_ITEM_ID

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
			_count_built_player_towers()
		)

	stars_earned = 0 if not is_win else 1
	end.get_node("Panel/MarginContainer/VBoxContainer/HBoxScore/Label2").text = MathUtils.format_int(score)
	end.get_node("Panel/MarginContainer/VBoxContainer/HBoxCoin/Label2").text = MathUtils.format_int(earned_coins)
	end.get_node("Panel/MarginContainer/VBoxContainer/HBoxScoreBest/Label2").text = MathUtils.format_int(int(ResourceManager.best_score))

	end.get_node("Panel/MarginContainer/VBoxContainer/HBoxContainer/TextureButton_1").pressed.connect(restart)
	end.get_node("Panel/MarginContainer/VBoxContainer/HBoxContainer/TextureButton_2").pressed.connect(exit_menu)

	main_scene.get_node("UI").add_child(end)
	AudioManager.on_battle_finished(is_win)
	_apply_end_theme_and_anim(end, is_win, -1)
	_add_modifiers_summary_label(end)
	GameSession.current_game_score = 0

func _add_modifiers_summary_label(modal: Control) -> void:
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
	lbl.add_theme_font_size_override("font_size", Typography.D_BODY_SM)
	lbl.add_theme_color_override("font_color", Color(0.72, 0.88, 1.0, 1.0))
	vbox.add_child(lbl)
	vbox.move_child(lbl, mini(2, vbox.get_child_count() - 1))

func tasks():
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

func _count_built_player_towers() -> int:
	var count := 0
	for bucket in ResourceManager.list_turret:
		if bucket is Array:
			for t in bucket:
				if is_instance_valid(t) and not AudioManager.to_bool(t.get("is_opponent")) and not AudioManager.to_bool(t.get("_is_ai_tower")) and not AudioManager.to_bool(t.get("is_phantom_clone")):
					count += 1
	return count

func _execute_restart() -> void:
	GameSession.reset_battle_runtime_state()
	GameSession.current_wave = 0
	GameSession.current_game_score = 0
	GameSession.current_money_in_game_session = GameConstants.get_campaign_starting_money(GameSession.current_level) if GameSession.game_mode == GameConstants.GameMode.CAMPAIGN else 500.0
	GameSession.start_base_health(ModifierSystem.get_base_hp_override() if GameSession.game_mode == GameConstants.GameMode.RANDOM_MODIFIERS else 10)
	GameSession.speed_game = GameConstants.SPEED_NORMAL_GAME_SESSION
	Engine.set_time_scale(GameConstants.SPEED_NORMAL_GAME_SESSION)
	UiManager.list_open_menu_turrets = []
	get_tree().paused = false
	get_tree().change_scene_to_file("res://Scenes/UI/GameScene.tscn")

## Прогресс кампании на диск: звёзды, снимок попытки, облачная синхронизация.
## Раньше запись происходила только локально, и после перезапуска игры
## пройденные уровни выглядели непройденными.
func _persist_campaign_result(level_num: int, stars: int, is_win: bool) -> void:
	if is_win:
		DataManager.record_campaign_level_result(level_num, stars)
		DataManager.clear_campaign_attempt_snapshot()
	else:
		DataManager.discard_campaign_attempt_progress()
	DataManager.write_file()
	_flush_cloud_progress()

## Кнопки финала кампании: слева «Выйти», справа — действие по результату.
## Победа: «Продолжить» (следующий уровень). Проигрыш: «Повторить» (этот же).
func _configure_end_buttons(modal: Node, is_win: bool, level_num: int) -> void:
	var row: String = "Panel/MarginContainer/VBoxContainer/HBoxContainer"
	var is_ru: bool = TranslationServer.get_locale().begins_with("ru")
	var exit_btn := modal.get_node_or_null(row + "/TextureButton_1") as BaseButton
	var action_btn := modal.get_node_or_null(row + "/TextureButton_2") as BaseButton
	if exit_btn != null:
		exit_btn.pressed.connect(exit_menu)
		_set_end_button_text(exit_btn, "Выйти" if is_ru else "Exit")
	if action_btn == null:
		return
	if is_win and _next_campaign_level(level_num) > 0:
		action_btn.pressed.connect(continue_next_level)
		_set_end_button_text(action_btn, "Продолжить" if is_ru else "Continue")
	elif is_win:
		# Кампания пройдена до конца — «продолжать» некуда, ведём на карту.
		action_btn.pressed.connect(exit_menu)
		_set_end_button_text(action_btn, "Продолжить" if is_ru else "Continue")
	else:
		action_btn.pressed.connect(restart)
		_set_end_button_text(action_btn, "Повторить" if is_ru else "Retry")

## Результат кампании должен уйти в облако, а не ждать следующего такта.
func _flush_cloud_progress() -> void:
	var sync = get_node_or_null("/root/ProgressSync")
	if sync != null and sync.has_method("flush_now"):
		sync.call("flush_now")

func _set_end_button_text(btn: BaseButton, text: String) -> void:
	var label := btn.get_node_or_null("Label") as Label
	if label != null:
		label.text = text
	elif btn is Button:
		(btn as Button).text = text

## Следующий уровень кампании, если для него есть волны; иначе 0.
func _next_campaign_level(from_level: int) -> int:
	var next_level: int = from_level + 1
	if next_level < 1 or next_level > GameConstants.CAMPAIGN_TOTAL_LEVELS:
		return 0
	var waves: Variant = DataManager.data_wave.get("level_%d" % next_level, [])
	if not (waves is Array) or (waves as Array).is_empty():
		return 0
	return next_level

func continue_next_level() -> void:
	var next_level: int = _next_campaign_level(int(GameSession.current_level))
	if next_level <= 0:
		exit_menu()
		return
	_flush_cloud_progress()
	open_chest_pressed(_execute_continue_to.bind(next_level))

func _execute_continue_to(level: int) -> void:
	DataManager.ensure_campaign_capacity(maxi(GameConstants.CAMPAIGN_TOTAL_LEVELS, level))
	GameSession.reset_battle_runtime_state()
	GameSession.current_level = level
	GameSession.current_wave = 0
	GameSession.current_game_score = 0
	GameSession.current_money_in_game_session = GameConstants.get_campaign_starting_money(level)
	GameSession.start_base_health(10)
	GameSession.speed_game = GameConstants.SPEED_NORMAL_GAME_SESSION
	Engine.set_time_scale(GameConstants.SPEED_NORMAL_GAME_SESSION)
	UiManager.list_open_menu_turrets = []
	GameSession.game_mode = GameConstants.GameMode.CAMPAIGN
	get_tree().paused = false
	get_tree().change_scene_to_file("res://Scenes/UI/GameScene.tscn")

func restart():
	_flush_cloud_progress()
	open_chest_pressed(_execute_restart)

func exit_menu():
	_flush_cloud_progress()
	open_chest_pressed()

func open_chest_pressed(after_open: Callable = Callable()):
	if is_instance_valid(end):
		end.queue_free()
	var card_counts: Array = _pending_card_counts if not _pending_card_counts.is_empty() else (
		[0, 0, 0, 0] if GameSession.game_mode == GameConstants.GameMode.CAMPAIGN else GameConstants.POST_BATTLE_REWARDS.get(stars_earned, [1, 0, 0, 0])
	)
	var total_cards := 0
	for c in card_counts:
		total_cards += maxi(0, int(c))
	if total_cards <= 0:
		_sync_profile_after_battle()
		if after_open.is_valid():
			after_open.call()
		else:
			get_tree().paused = false
			Engine.time_scale = 1.0
			var is_mob := OS.get_name() in ["Android", "iOS"]
			if GameSession.game_mode == GameConstants.GameMode.CAMPAIGN:
				get_tree().change_scene_to_file("res://Scenes/Mobile/company_world_mobile.tscn" if is_mob else "res://Scenes/UI/company_world.tscn")
			else:
				get_tree().change_scene_to_file("res://Scenes/Mobile/Menu_mobile.tscn" if is_mob else "res://Scenes/UI/Menu.tscn")
		return
	var box_card = GameConstants.get_random_card_pairs(card_counts)
	var i = 0
	while i < box_card.size():
		if box_card[i][1] == 0:
			box_card.remove_at(i)
		else:
			i += 1
	var chest_item_id: int = _pending_chest_item_id if DataManager.TYPE_ITEMS.has(_pending_chest_item_id) else GameConstants.BATTLE_CHEST_ITEM_ID
	DataManager.TYPE_ITEMS[chest_item_id][0].call(box_card)
	DataManager.write_file()
	var choose_buy = BUY_BOX_OPEN_SCENE.instantiate()
	choose_buy.setup(box_card, DataManager.TYPE_ITEMS[chest_item_id][2], DataManager.TYPE_ITEMS[chest_item_id][4], not after_open.is_valid(), after_open)
	_sync_profile_after_battle()
	get_tree().current_scene.get_node("UI").add_child(choose_buy)

func _sync_profile_after_battle() -> void:
	if ProfileManager and ProfileManager.has_method("sync_profile_to_cloud"):
		await ProfileManager.sync_profile_to_cloud()
