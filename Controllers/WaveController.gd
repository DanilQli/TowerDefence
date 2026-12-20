# Controllers/WaveController.gd
extends Node

signal wave_boss_spawned(boss: Node, wave_num: int)

var main_scene
var wave_data_all: Array
var wave_data: Array
var enemies_in_wave: int
var gift_controller
var game_end_controller
var current_wave_index: int = -1
var local_wave: int = 0
var active_spawn_sequences: int = 0
var rng = RandomNumberGenerator.new()
var _endless_rng = RandomNumberGenerator.new()
var _scene_cache: Dictionary = {}

func _load_enemy_scene(path: String) -> PackedScene:
	if _scene_cache.has(path):
		return _scene_cache[path] as PackedScene
	var sc: PackedScene = load(path) as PackedScene
	if sc != null:
		_scene_cache[path] = sc
	return sc

func _is_primary_player_controller() -> bool:
	if is_instance_valid(main_scene) and ("is_player" in main_scene):
		return AudioManager.to_bool(main_scene.is_player, true)
	return true

func initialize(scene: Node, waves_data = null):
	main_scene = scene
	local_wave = 0
	current_wave_index = -1
	active_spawn_sequences = 0
	if waves_data:
		wave_data_all = waves_data
	else:
		var key = "level_" + str(GameSession.current_level)
		if GameSession.is_modifiers_mode() and ModifierSystem != null and ModifierSystem.battle_level > 0:
			key = "level_" + str(ModifierSystem.battle_level)
		if DataManager.data_wave.has(key):
			wave_data_all = DataManager.data_wave[key]
		else:
			wave_data_all = []

	gift_controller = main_scene.gift_controller
	game_end_controller = main_scene.game_end_controller
	if GameSession.game_mode == GameConstants.GameMode.PVP and PvPSession.room_id != "":
		_endless_rng.seed = hash("pvp_endless_" + str(PvPSession.room_id))
	else:
		_endless_rng.randomize()

func _is_endless_wave_mode() -> bool:
	return GameSession.game_mode not in [GameConstants.GameMode.CAMPAIGN, GameConstants.GameMode.RANDOM_MODIFIERS]

func retrieve_wave_data() -> Array:
	if local_wave >= wave_data_all.size():
		if _is_endless_wave_mode():
			while wave_data_all.size() <= local_wave:
				wave_data_all.append(WaveGenerator.generate_wave(wave_data_all.size() + 1, _endless_rng))
		else:
			return []
	wave_data = wave_data_all[local_wave]
	if _is_primary_player_controller() and GameSession.game_mode in [GameConstants.GameMode.SANDBOX, GameConstants.GameMode.CAMPAIGN]:
		if local_wave > 0 and local_wave % 10 == 0:
			if is_instance_valid(main_scene) and is_instance_valid(main_scene.gift_controller) and not main_scene.gift_controller.have_open_present:
				main_scene.gift_controller.launch_gift_box(local_wave)
	if GameSession.is_modifiers_mode() and ModifierSystem != null and ModifierSystem.is_active():
		wave_data = ModifierSystem.prepare_wave(wave_data, local_wave + 1)
	local_wave += 1
	if _is_primary_player_controller():
		GameSession.current_wave = local_wave
		if GameSession.is_modifiers_mode() and ModifierSystem != null and ModifierSystem.is_active():
			ModifierSystem.on_wave_started(local_wave)
			if ModifierSystem.should_reshuffle_runes(local_wave):
				_reshuffle_modifier_runes()
	enemies_in_wave = wave_data.size()
	return wave_data

func _reshuffle_modifier_runes() -> void:
	if not is_instance_valid(main_scene):
		return
	var map_node: Variant = main_scene.get("map_node") if ("map_node" in main_scene) else main_scene.get_node_or_null("Map")
	if not is_instance_valid(map_node):
		return
	# Сид из модификаторов: в PvP клетки переставляются синхронно у обоих игроков.
	RuneSystem.reshuffle_modifier_runes(map_node, ModifierSystem.get_reshuffle_seed(local_wave))
	ModifierSystem.notify_runes_reshuffled()

func spawn_enemies(wave: Array, enemy_progress = null):
	if not is_instance_valid(self) or not is_inside_tree() or not is_instance_valid(main_scene):
		return
	var has_custom_progress: bool = (typeof(enemy_progress) in [TYPE_FLOAT, TYPE_INT] and float(enemy_progress) >= 0.0)
	var spawn_wave_num: int = maxi(1, local_wave)
	if not has_custom_progress and _is_primary_player_controller():
		AudioManager.play_combat_sfx("wave_start", main_scene)

	active_spawn_sequences += 1
	if main_scene.has_node("UI/HUD/InfoBar/H3/WaveValue"):
		main_scene.get_node("UI/HUD/InfoBar/H3/WaveValue").text = str(spawn_wave_num)
	else:
		var wv = main_scene.find_child("WaveValue", true, false) as Label
		if wv:
			wv.text = str(spawn_wave_num)

	for unit in wave:
		while is_instance_valid(self) and is_inside_tree() and get_tree().paused:
			await get_tree().create_timer(0.1, false).timeout
		if not is_instance_valid(self) or not is_inside_tree() or not is_instance_valid(main_scene):
			active_spawn_sequences = maxi(0, active_spawn_sequences - 1)
			return

		var unit_type: String = str(unit[0])
		var delay: float = float(unit[1])
		var speed_mult: float = float(unit[2]) if unit.size() >= 3 else 1.0
		var hp_mult: float = float(unit[3]) if unit.size() >= 4 else 1.0

		var enemy_scene_path: String = ""
		var enemy_id: int = 0
		var is_boss: bool = false

		if unit_type.begins_with("BOSS_"):
			is_boss = true
			var boss_num: int = clampi(int(unit_type.split("_")[1]), 1, 13)
			enemy_id = boss_num - 1
			enemy_scene_path = "res://Scenes/EnemiesBoss/Enemy_boss_" + str(boss_num) + ".tscn"
		elif unit_type.begins_with("Enemy_"):
			is_boss = false
			var parts = unit_type.split("_")
			if parts.size() > 1:
				enemy_id = int(parts[1]) - 1
			enemy_scene_path = "res://Scenes/Enemies/" + unit_type + ".tscn"
		else:
			is_boss = false
			enemy_scene_path = "res://Scenes/Enemies/" + unit_type + ".tscn"
			enemy_id = int(unit_type.split("_")[1]) - 1

		var enemy_scene: PackedScene = _load_enemy_scene(enemy_scene_path)
		if enemy_scene == null:
			push_error("❌ [WaveController] Не удалось загрузить врага: " + enemy_scene_path)
			await get_tree().create_timer(delay, false).timeout
			if not is_instance_valid(self) or not is_inside_tree():
				active_spawn_sequences = maxi(0, active_spawn_sequences - 1)
				return
			continue

		var enemy = enemy_scene.instantiate()
		if enemy == null:
			push_error("❌ [WaveController] Ошибка создания экземпляра: " + enemy_scene_path)
			await get_tree().create_timer(delay, false).timeout
			if not is_instance_valid(self) or not is_inside_tree():
				active_spawn_sequences = maxi(0, active_spawn_sequences - 1)
				return
			continue

		enemy.names = unit_type
		enemy.id = enemy_id
		enemy.duration_speed_mod = 0
		enemy.set_meta("spawn_wave", spawn_wave_num)

		if is_boss:
			if not has_custom_progress:
				enemy.set_meta("is_wave_boss", true)
				if is_instance_valid(main_scene) and main_scene.has_method("consume_boss_race_buff_for_wave"):
					if main_scene.consume_boss_race_buff_for_wave(spawn_wave_num):
						enemy.set_meta("boss_race_hp_buff", true)
			if GameConstants.DATA_ENEMY_BOSS.has(enemy.id):
				enemy.hp = float(GameConstants.DATA_ENEMY_BOSS[enemy.id].hp) * hp_mult
				enemy.speed = float(GameConstants.DATA_ENEMY_BOSS[enemy.id].speed) * speed_mult
			else:
				enemy.hp = 1000.0 * hp_mult
				enemy.speed = 100.0 * speed_mult
			enemy.current_speed = enemy.speed
			if enemy.has_signal("stone"):
				enemy.stone.connect(main_scene.on_stone)
			if enemy.has_signal("signal_spawn_enemies"):
				enemy.signal_spawn_enemies.connect(main_scene.on_signal_spawn_enemies)
		else:
			if GameConstants.DATA_ENEMY.has(enemy.id):
				enemy.hp = float(GameConstants.DATA_ENEMY[enemy.id].hp) * hp_mult
				enemy.speed = float(GameConstants.DATA_ENEMY[enemy.id].speed) * speed_mult
			else:
				enemy.hp = 100.0 * hp_mult
				enemy.speed = 100.0 * speed_mult
			enemy.current_speed = enemy.speed

		if GameSession.is_modifiers_mode() and ModifierSystem != null and ModifierSystem.is_active():
			enemy.hp = float(enemy.hp) * ModifierSystem.get_enemy_hp_mult(is_boss)
			enemy.speed = float(enemy.speed) * ModifierSystem.get_enemy_speed_mult(is_boss)
			enemy.current_speed = enemy.speed

		if "is_spectator_enemy" in enemy:
			var is_pvp_ai = GameSession.game_mode == GameConstants.GameMode.PVP_AI
			if is_pvp_ai:
				enemy.is_spectator_enemy = false
			elif "is_player" in main_scene:
				enemy.is_spectator_enemy = not main_scene.is_player
			else:
				enemy.is_spectator_enemy = false

		if not is_instance_valid(main_scene.map_node):
			enemy.queue_free()
			active_spawn_sequences = maxi(0, active_spawn_sequences - 1)
			return

		var path_node = main_scene.map_node.get_node_or_null("Path")

		if path_node and path_node.get_child_count() > 0:
			var path_index = rng.randi_range(0, path_node.get_child_count() - 1)
			var path_child = path_node.get_child(path_index)

			if path_child is Path2D:
				path_child.add_child(enemy, true)
				enemy.progress = float(enemy_progress) if has_custom_progress else 0.0
				if is_boss and not has_custom_progress:
					wave_boss_spawned.emit(enemy, spawn_wave_num)
			else:
				enemy.queue_free()
		else:
			enemy.queue_free()

		await get_tree().create_timer(delay, false).timeout
		if not is_instance_valid(self) or not is_inside_tree() or not is_instance_valid(main_scene):
			active_spawn_sequences = maxi(0, active_spawn_sequences - 1)
			return

	active_spawn_sequences = maxi(0, active_spawn_sequences - 1)
	if not has_custom_progress:
		_evaluate_wave_end_bank_interest()
	if not has_custom_progress and _is_primary_player_controller():
		AudioManager.play_combat_sfx("wave_complete", main_scene)
	if not has_custom_progress and (local_wave < wave_data_all.size() or _is_endless_wave_mode()):
		# Перерыв между волнами: окно спавна WAVE_DURATION + WAVE_BREAK.
		await get_tree().create_timer(WaveGenerator.WAVE_BREAK, false).timeout
		while is_instance_valid(self) and is_inside_tree() and get_tree().paused:
			await get_tree().create_timer(0.1, false).timeout
		if is_instance_valid(self) and is_inside_tree() and is_instance_valid(main_scene):
			start_next_wave()

func _evaluate_wave_end_bank_interest():
	if not is_instance_valid(main_scene):
		return
	var map_node: Node = main_scene.get("map_node") if ("map_node" in main_scene) else main_scene.get_node_or_null("Map")
	if not is_instance_valid(map_node):
		return
	if main_scene.has_method("get_meta") and AudioManager.to_bool(main_scene.get_meta("is_ai_player", false)):
		var ai_gold: float = float(main_scene.get_meta("ai_money", 0.0))
		MoneyTower.evaluate_wave_end_compound_interest(map_node, ai_gold, true)
		return
	if "is_player" in main_scene and not bool(main_scene.is_player):
		return
	MoneyTower.evaluate_wave_end_compound_interest(map_node, GameSession.current_money_in_game_session, false)

func set_wave_data(waves: Array):
	wave_data_all = waves

func start_next_wave():
	if local_wave >= 1:
		_evaluate_wave_end_bank_interest()
	current_wave_index = local_wave
	wave_data = retrieve_wave_data()
	if wave_data.size() > 0:
		spawn_enemies(wave_data)

