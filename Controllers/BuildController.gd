extends Node

const RANGE_OVERLAY_TEX: Texture2D = preload("res://Assets/Props/range_overlay.png")

var main_scene
var build_mode := false
var native_drag_active := false
var build_valid := false
var build_location
var build_type
var build_tile

func initialize(scene):
	main_scene = scene

func is_tower_limit_reached() -> bool:
	if ModifierSystem == null or not ModifierSystem.is_active():
		return false
	var limit: int = ModifierSystem.get_max_towers()
	if limit <= 0:
		return false
	return count_player_towers() >= limit

func count_player_towers() -> int:
	var count: int = 0
	for bucket in ResourceManager.list_turret:
		if not (bucket is Array):
			continue
		for tower in bucket:
			if is_instance_valid(tower) and not AudioManager.to_bool(tower.get("is_opponent")) and not AudioManager.to_bool(tower.get("_is_ai_tower")) and not AudioManager.to_bool(tower.get("is_phantom_clone")):
				count += 1
	return count

func apply_build_cost_modifiers(cost: float) -> float:
	if ModifierSystem == null or not ModifierSystem.is_active():
		return cost
	return MathUtils.round_to_dec(cost * ModifierSystem.get_build_cost_mult(), 1)

func initiate_build_mode(tower_type: String, tower_index: int) -> bool:
	TowerSynthesis.cancel_pending_selection(main_scene, true)
	if is_instance_valid(main_scene) and "spell_controller" in main_scene and is_instance_valid(main_scene.spell_controller) and bool(main_scene.spell_controller.is_aiming):
		main_scene.spell_controller.cancel_aiming()
	while UiManager.list_open_menu_turrets.size() > 0:
		var menu = UiManager.list_open_menu_turrets.pop_at(0)
		if is_instance_valid(menu):
			if menu.get_parent() == main_scene:
				menu.queue_free()
			else:
				menu.hide()

	if build_mode:
		cancel_build_mode()

	var build_name = tower_type + "T1"
	var base_cost: float = float(GameConstants.DATA_TOWER[int(tower_type.split("_")[1]) - 1].cost_in_session)
	var cost: float = base_cost
	if tower_type == "Turret_6":
		cost = MoneyTower.get_bank_build_cost_for_session(base_cost, main_scene.map_node, false)
	elif tower_type == "Turret_12":
		cost = LinkTower.get_link_build_cost_for_session(base_cost)
	elif tower_type == "Turret_15":
		cost = MimicTower.get_mimic_build_cost_for_session(base_cost)
	elif GameSession.get_battle_mastery_lvl(DataManager.keys[tower_index - 1]) >= 3:
		cost = MathUtils.round_to_dec(cost * (1 - GameConstants.CARDS_MASTERY_MODIFICATOR_LVL[2][0]), 1)

	cost = apply_build_cost_modifiers(cost)
	if is_tower_limit_reached():
		AudioManager.play_combat_sfx("tower_invalid", main_scene)
		return false
	if GameSession.current_money_in_game_session < cost:
		AudioManager.play_combat_sfx("tower_invalid", main_scene)
		return false
	build_type = build_name
	build_mode = true
	if not set_tower_preview(build_type, main_scene.get_global_mouse_position()):
		build_mode = false
		return false
	AudioManager.play_combat_sfx("tower_select", main_scene)
	return true

func update_tower_preview_ui(new_position: Vector2, color: String):
	if not main_scene.get_node("UI").has_node("TowerPreview"):
		return # ничего не делать, если preview удалён

	var tower_preview = main_scene.get_node("UI/TowerPreview")
	tower_preview.position = new_position

	var drag_tower = tower_preview.get_node("DragTower")
	var sprite = tower_preview.get_node("Sprite")

	var new_color = Color(color)
	if drag_tower.modulate != new_color:
		drag_tower.modulate = new_color
		sprite.modulate = new_color

func set_tower_preview(tower_type: String, mouse_position: Vector2) -> bool:
	var scene: PackedScene = TurretFactory.get_scene(tower_type)
	if not scene:
		push_error("Не удалось загрузить превью башни: " + tower_type)
		return false
	var drag_tower = scene.instantiate()
	# TowerBase uses this ID to resolve the locally selected skin in _ready().
	drag_tower.turret_id = tower_type
	drag_tower.name = "DragTower"
	var control = Control.new()
	control.mouse_filter = Control.MOUSE_FILTER_IGNORE

	control.add_child(drag_tower, true)

	var range_texture = Sprite2D.new()
	var tower_idx: int = int(tower_type.substr(0, tower_type.length() - 2).split("_")[1]) - 1
	var spec: Dictionary = GameConstants.DATA_TOWER[tower_idx]
	var scaling: float = 0.1
	if spec.type_attack != 4:
		var raw_r: Variant = spec.get("parametr_" + str(spec.parametr_range), [])
		var range_px: float = 0.0
		var bdata: Dictionary = GameSession.get_battle_tower_data(tower_type)
		if raw_r is Dictionary:
			var card_lvl: int = clampi(int(bdata.get("level", 0)), 0, 9)
			var row: Variant = (raw_r as Dictionary).get(card_lvl, (raw_r as Dictionary).get(0, []))
			range_px = float(row[0]) if row is Array and not (row as Array).is_empty() else float(row)
		elif raw_r is Array and not (raw_r as Array).is_empty():
			range_px = float((raw_r as Array)[0])
		range_px *= GameSession.get_gift_stat_multiplier(tower_type, "range")
		range_px *= TowerBase.get_preview_ability_range_multiplier(tower_type, bdata)
		scaling = range_px / 600.0

	range_texture.scale = Vector2(scaling, scaling)
	range_texture.set_meta("base_scale", scaling)
	range_texture.texture = RANGE_OVERLAY_TEX
	range_texture.modulate = Color("ad54ff3c")
	range_texture.name = "Sprite"
	control.add_child(range_texture, true)

	control.position = mouse_position
	control.name = "TowerPreview"

	main_scene.get_node("UI").add_child(control, true)
	main_scene.get_node("UI").move_child(control, 0)
	return true

func cancel_build_mode():
	build_mode = false
	build_valid = false
	native_drag_active = false

	var ui_node = main_scene.get_node("UI")
	if ui_node.has_node("TowerPreview"):
		var preview = ui_node.get_node("TowerPreview")
		# Remove it immediately; queue_free alone leaves the name occupied until
		# frame end, so a new preview could be renamed and become unfindable.
		ui_node.remove_child(preview)
		preview.queue_free()

func verify_and_build():
	if build_valid:
		var tower_index = int(build_type.left(build_type.length() - 2).split("_")[1]) - 1
		var base_cost: float = float(GameConstants.DATA_TOWER[tower_index].cost_in_session)
		var required_cost: float = base_cost
		if build_type == "Turret_6T1":
			required_cost = MoneyTower.get_bank_build_cost_for_session(base_cost, main_scene.map_node, false)
		elif build_type == "Turret_12T1":
			required_cost = LinkTower.get_link_build_cost_for_session(base_cost)
		elif build_type == "Turret_15T1":
			required_cost = MimicTower.get_mimic_build_cost_for_session(base_cost)
		elif GameSession.get_battle_mastery_lvl(DataManager.keys[tower_index]) >= 3:
			required_cost = MathUtils.round_to_dec(required_cost * (1 - GameConstants.CARDS_MASTERY_MODIFICATOR_LVL[2][0]), 1)
		required_cost = apply_build_cost_modifiers(required_cost)
		if is_tower_limit_reached():
			AudioManager.play_combat_sfx("tower_invalid", main_scene)
			return
		if GameSession.current_money_in_game_session < required_cost:
			AudioManager.play_combat_sfx("tower_invalid", main_scene)
			return
		var turret = TurretFactory.create_turret(build_type, build_location)
		if not turret:
			Logger.log(Logger.LogLevel.ERROR, "❌ Не удалось создать башню: " + " " + str(build_type))
			return

		var turret_layer = main_scene.map_node.get_node("Turret")
		turret.position = build_location
		turret.name = build_type + "_1"
		turret.built = true
		turret.set_meta("build_cost_paid", required_cost)
		if build_type == "Turret_6T1" and MoneyTower.is_seed_capital_selected_in_data(GameSession.get_battle_tower_data("Turret_6T1")):
			MoneyTower.mark_seed_capital_used(main_scene.map_node, false)
		turret_layer.add_child(turret)
		AudioManager.play_combat_sfx("tower_place", main_scene)
		if turret.turret_id == "Turret_19T1":
			AudioManager.play_combat_sfx("turret_resonator_charge", turret, 0.72, -3.0)
		elif turret.turret_id == "Turret_20T1":
			AudioManager.play_combat_sfx("turret_echoarchive_build", turret, 0.90, -1.5)
		TasksManager.record_build(tower_index)
		turret.get_node("Menu").setup(turret.id)
		RuneSystem.hide_rune_tooltip(main_scene.get_tree().current_scene)
		RuneSystem.apply_tile_rune_to_tower(main_scene.map_node, turret)

		var excl = main_scene.map_node.get_node("TowerExlusion")
		turret.set_meta("bound_excl_cell", build_tile)
		excl.set_cell(build_tile, 0, Vector2i(0, 4))

		# Чистим клетку, когда башня удаляется (без лямбд)
		turret.tree_exited.connect(turret._on_turret_tree_exited.bind(main_scene.map_node.get_node("TowerExlusion"), build_tile))
		TowerSynthesis.apply_pedestal_bonus_on_build(main_scene.map_node, build_tile, turret)
		turret.ui_system.update_menu()
		turret.ui_system.update_menu_upgrade()
		GameSession.spend_money(required_cost)
		main_scene.ui_controller._on_money_changed()
	else:
		AudioManager.play_combat_sfx("tower_invalid", main_scene)


func update_tower_preview():
	# Получаем позицию мыши в глобальных координатах экрана/мира
	var mouse_position = main_scene.get_global_mouse_position()

	# Нам нужно перевести это в локальные координаты тайловой карты,
	# чтобы понять, над какой клеткой мы находимся.
	var tilemap = main_scene.map_node.get_node("TowerExlusion")

	# Переводим глобальную позицию мыши в локальную позицию тайлмапа
	var local_mouse_pos = tilemap.to_local(mouse_position)

	var current_tile = tilemap.local_to_map(local_mouse_pos)

	# Получаем центр тайла в локальных координатах
	var tile_position_local = tilemap.map_to_local(current_tile)

	# Переводим обратно в глобальные, чтобы отрисовать превью в правильном месте на экране
	var tile_position_global = tilemap.to_global(tile_position_local)

	var ground = main_scene.map_node.get_node_or_null("Ground")
	var ground_cell = ground.local_to_map(ground.to_local(tile_position_global)) if ground else current_tile
	if ground and ground.get_cell_source_id(ground_cell) != -1 and tilemap.get_cell_source_id(current_tile) == -1:
		update_tower_preview_ui(tile_position_global, "008000") # Используем глобальную
		build_valid = true
		build_location = tile_position_local # Строим в локальных (так как add_child к карте)
		build_tile = current_tile
	else:
		update_tower_preview_ui(tile_position_global, "ff0000")
		build_valid = false
	_sync_preview_rune_feedback(current_tile)

func _sync_preview_rune_feedback(cell: Vector2i) -> void:
	var preview: Control = main_scene.get_node_or_null("UI/TowerPreview") as Control
	if not is_instance_valid(preview) or not is_instance_valid(main_scene.map_node):
		return
	var rtile: RuneTile = RuneSystem.get_rune_tile_at_cell(main_scene.map_node, cell)
	var has_pedestal: bool = TowerSynthesis.has_crystal_pedestal(main_scene.map_node, cell) and build_valid
	var sprite: Sprite2D = preview.get_node_or_null("Sprite") as Sprite2D
	if is_instance_valid(sprite) and sprite.has_meta("base_scale"):
		var bscale: float = float(sprite.get_meta("base_scale"))
		var rmult: float = 1.28 if (rtile != null and rtile.rune_id == "SNIPER_NEST") else 1.0
		sprite.scale = Vector2(bscale * rmult, bscale * rmult)
	var ped_hint: PanelContainer = preview.get_node_or_null("PedestalHint") as PanelContainer
	if has_pedestal:
		if not is_instance_valid(ped_hint):
			ped_hint = PanelContainer.new()
			ped_hint.name = "PedestalHint"
			ped_hint.mouse_filter = Control.MOUSE_FILTER_IGNORE
			var psb := StyleBoxFlat.new()
			psb.bg_color = Color(0.04, 0.11, 0.16, 0.95)
			psb.border_color = Color(0.32, 0.94, 1.0, 0.95)
			psb.set_border_width_all(1)
			psb.set_corner_radius_all(8)
			psb.content_margin_left = 8.0
			psb.content_margin_right = 8.0
			psb.content_margin_top = 4.0
			psb.content_margin_bottom = 4.0
			ped_hint.add_theme_stylebox_override("panel", psb)
			var plbl := Label.new()
			plbl.name = "Lbl"
			plbl.mouse_filter = Control.MOUSE_FILTER_IGNORE
			plbl.add_theme_font_size_override("font_size", Typography.D_CAPTION)
			plbl.add_theme_color_override("font_color", Color(0.78, 0.98, 1.0, 1.0))
			ped_hint.add_child(plbl)
			preview.add_child(ped_hint)
		var p_txt: Label = ped_hint.get_node("Lbl") as Label
		p_txt.text = main_scene.tr("KEY_SYNTH_PEDESTAL_HINT")
		ped_hint.visible = true
		ped_hint.position = Vector2(-110.0, -104.0 if (rtile != null) else -68.0)
	elif is_instance_valid(ped_hint):
		ped_hint.visible = false
	var hint: PanelContainer = preview.get_node_or_null("RuneHint") as PanelContainer
	if rtile == null or not build_valid:
		if is_instance_valid(hint):
			hint.visible = false
		return
	var def: Dictionary = RuneSystem.get_rune_def(rtile.rune_id)
	if def.is_empty():
		return
	var accent: Color = def["color"] as Color
	if not is_instance_valid(hint):
		hint = PanelContainer.new()
		hint.name = "RuneHint"
		hint.mouse_filter = Control.MOUSE_FILTER_IGNORE
		var sb := StyleBoxFlat.new()
		sb.bg_color = Color(0.05, 0.08, 0.14, 0.94)
		sb.border_color = accent
		sb.set_border_width_all(1)
		sb.set_corner_radius_all(8)
		sb.content_margin_left = 8.0
		sb.content_margin_right = 8.0
		sb.content_margin_top = 4.0
		sb.content_margin_bottom = 4.0
		hint.add_theme_stylebox_override("panel", sb)
		var lbl := Label.new()
		lbl.name = "Lbl"
		lbl.mouse_filter = Control.MOUSE_FILTER_IGNORE
		lbl.add_theme_font_size_override("font_size", Typography.D_CAPTION)
		hint.add_child(lbl)
		preview.add_child(hint)
	var sb_cur := hint.get_theme_stylebox("panel") as StyleBoxFlat
	if sb_cur:
		sb_cur.border_color = accent
	var hlbl: Label = hint.get_node("Lbl") as Label
	hlbl.text = "%s %s (%s)" % [str(def["symbol"]), main_scene.tr(str(def["name_key"])), main_scene.tr(str(def["short_key"]))]
	hlbl.add_theme_color_override("font_color", accent.lightened(0.20))
	hint.visible = true
	hint.position = Vector2(-110.0, -68.0)

func _input(event):
	if build_mode:
		# На телефоне и ПК: движение мыши/пальца обновляет превью
		if event is InputEventMouseMotion:
			update_tower_preview()

		# На ПК: Клик ЛКМ подтверждает (если не через Drag&Drop)
		if event.is_action_released("ui_accept") and not native_drag_active:
			verify_and_build()
			cancel_build_mode()
		if event.is_action_released("ui_cancel"):
			AudioManager.play_combat_sfx("tower_sell", main_scene)
			cancel_build_mode()
