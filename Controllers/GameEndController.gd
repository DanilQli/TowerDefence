## GameEndController — тонкий UI-слой финала боя (ПК).
## Логика наград/прогресса/сундуков — в Controllers/ResultService.gd (общей
## для ПК и мобайла); здесь только сцены, шрифты, анимации и переходы.
extends Node

const END_GAME_COMPANY_SCENE: PackedScene = preload("res://Scenes/SupportScenes/end_game_company.tscn")
const END_GAME_SCENE: PackedScene = preload("res://Scenes/SupportScenes/EndGame.tscn")
const BUY_BOX_OPEN_SCENE: PackedScene = preload("res://Scenes/SupportScenes/buy_box_open.tscn")

var main_scene
var stars_earned := 0
var end
var game_ended := false
var _service: RefCounted = preload("res://Controllers/ResultService.gd").new()

func initialize(scene):
	main_scene = scene
	_service.initialize(scene)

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
	var ctx: Dictionary = _service.begin_campaign()
	stars_earned = int(ctx["stars_earned"])
	var level_num: int = int(ctx["level_num"])

	end.get_node(panel_root + "/HBoxStar/Label2").text = MathUtils.format_int(int(ctx["money_dop"]))
	end.get_node(panel_root + "/HBoxScore/Label2").text = MathUtils.format_int(int(ctx["score"]))
	end.get_node(panel_root + "/HBoxCoin/Label2").text = MathUtils.format_int(int(ctx["base_gold"]))
	end.get_node(panel_root + "/HBoxScoreBest/Label2").text = MathUtils.format_int(int(ResourceManager.best_score))

	_service.configure_end_buttons(end, bool(ctx["is_win"]), level_num, exit_menu, continue_next_level, restart)

	main_scene.get_node("UI").add_child(end)
	AudioManager.on_battle_finished(bool(ctx["is_win"]))
	_apply_end_theme_and_anim(end, bool(ctx["is_win"]), stars_earned)

	var diamonds_earned := int(ctx["diamonds_earned"])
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

	if bool(ctx["is_first_clear_win"]) and level_num == SpellCatalog.UNLOCK_AFTER_CAMPAIGN_LEVEL:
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

func end_game():
	if GameSession.game_mode in [GameConstants.GameMode.PVP, GameConstants.GameMode.PVP_AI]:
		return
	if game_ended:
		return
	TowerSynthesis.cancel_pending_selection(main_scene, true)
	game_ended = true
	_service.tasks()
	get_tree().paused = true
	end = END_GAME_SCENE.instantiate()

	var ctx: Dictionary = _service.begin_sandbox()
	stars_earned = int(ctx["stars_earned"])

	end.get_node("Panel/MarginContainer/VBoxContainer/HBoxScore/Label2").text = MathUtils.format_int(int(ctx["score"]))
	end.get_node("Panel/MarginContainer/VBoxContainer/HBoxCoin/Label2").text = MathUtils.format_int(int(ctx["earned_coins"]))
	end.get_node("Panel/MarginContainer/VBoxContainer/HBoxScoreBest/Label2").text = MathUtils.format_int(int(ResourceManager.best_score))

	end.get_node("Panel/MarginContainer/VBoxContainer/HBoxContainer/TextureButton_1").pressed.connect(restart)
	end.get_node("Panel/MarginContainer/VBoxContainer/HBoxContainer/TextureButton_2").pressed.connect(exit_menu)

	main_scene.get_node("UI").add_child(end)
	AudioManager.on_battle_finished(bool(ctx["is_win"]))
	_apply_end_theme_and_anim(end, bool(ctx["is_win"]), -1)

## Награда: только золото и случайные карты (без алмазов и бонусных сундуков).
func end_game_modifiers(win_by_waves: bool = true):
	if GameSession.game_mode in [GameConstants.GameMode.PVP, GameConstants.GameMode.PVP_AI]:
		return
	if game_ended:
		return
	TowerSynthesis.cancel_pending_selection(main_scene, true)
	game_ended = true
	_service.tasks()
	get_tree().paused = true
	end = END_GAME_SCENE.instantiate()

	var ctx: Dictionary = _service.begin_modifiers(win_by_waves)
	stars_earned = int(ctx["stars_earned"])

	end.get_node("Panel/MarginContainer/VBoxContainer/HBoxScore/Label2").text = MathUtils.format_int(int(ctx["score"]))
	end.get_node("Panel/MarginContainer/VBoxContainer/HBoxCoin/Label2").text = MathUtils.format_int(int(ctx["earned_coins"]))
	end.get_node("Panel/MarginContainer/VBoxContainer/HBoxScoreBest/Label2").text = MathUtils.format_int(int(ResourceManager.best_score))

	end.get_node("Panel/MarginContainer/VBoxContainer/HBoxContainer/TextureButton_1").pressed.connect(restart)
	end.get_node("Panel/MarginContainer/VBoxContainer/HBoxContainer/TextureButton_2").pressed.connect(exit_menu)

	main_scene.get_node("UI").add_child(end)
	AudioManager.on_battle_finished(bool(ctx["is_win"]))
	_apply_end_theme_and_anim(end, bool(ctx["is_win"]), -1)
	_service.add_modifiers_summary_label(end, Typography.D_BODY_SM)

func tasks():
	_service.tasks()

func _count_built_player_towers() -> int:
	return _service.count_built_player_towers()

func _execute_restart() -> void:
	_service.prepare_restart()
	get_tree().change_scene_to_file("res://Scenes/UI/GameScene.tscn")

func _flush_cloud_progress() -> void:
	_service.flush_cloud_progress()

func _next_campaign_level(from_level: int) -> int:
	return _service.next_campaign_level(from_level)

func continue_next_level() -> void:
	var next_level: int = _service.next_campaign_level(int(GameSession.current_level))
	if next_level <= 0:
		exit_menu()
		return
	_flush_cloud_progress()
	open_chest_pressed(_execute_continue_to.bind(next_level))

func _execute_continue_to(level: int) -> void:
	_service.prepare_continue(level)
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
	var card_counts: Array = _service.resolve_card_counts()
	if _service.total_cards(card_counts) <= 0:
		_service.sync_profile_after_battle()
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
	var box_card: Array = _service.build_box_card(card_counts)
	var chest_item_id: int = _service.chest_item_id_for_open()
	_service.grant_chest_cards(box_card, chest_item_id)
	var choose_buy = BUY_BOX_OPEN_SCENE.instantiate()
	choose_buy.setup(box_card, DataManager.TYPE_ITEMS[chest_item_id][2], DataManager.TYPE_ITEMS[chest_item_id][4], not after_open.is_valid(), after_open)
	_service.sync_profile_after_battle()
	get_tree().current_scene.get_node("UI").add_child(choose_buy)
