extends SceneTree
## Прогон боя в редакторе (headless): башни, волны, урон, поражение.
## Запуск: godot --headless --path . -s Tests/play_probe.gd   (exit 0 = ОК)

const _GC := preload("res://Systems/GameConstants.gd")
const MONEY := 5000
const WAVES_TO_RUN := 3

var _tile := Vector2i.ZERO
var _loc := Vector2.ZERO

func _init() -> void:
	_run.call_deferred()

func _run() -> void:
	await process_frame
	var fails: Array[String] = []
	await _setup()
	var gs: Node = root.get_node_or_null("GameSession")
	var main: Node = root.get_node_or_null("GameScene")
	if gs == null or main == null:
		print("PROBE FAIL: main scene nodes missing")
		quit(1)
		return
	if not _pick_valid_tile(main):
		print("PROBE FAIL: no valid build tile")
		quit(1)
		return
	gs.current_money_in_game_session = MONEY
	if not await _build_towers(main, fails):
		for f in fails:
			print("PROBE FAIL: " + f)
		quit(1)
		return
	var built: int = main.map_node.get_node("Turret").get_child_count()
	var spawned_total := 0
	var wave: Node = main.wave_controller
	for i in WAVES_TO_RUN:
		wave.start_next_wave()
		await _wait_ms(1200)
		var enemies: Array[Node] = get_nodes_in_group("enemies")
		if enemies.is_empty():
			fails.append("wave %d: no enemies spawned" % (i + 1))
		spawned_total += enemies.size()
		await _wait_ms(3500)
		if gs.base_health <= 0:
			fails.append("defeat during wave loop (base died)")
			break
	var money_now: float = gs.current_money_in_game_session
	if not money_now < MONEY:
		fails.append("money did not decrease: %.1f -> %.1f" % [float(MONEY), money_now])
	var alive_with_hp := 0
	for e in get_nodes_in_group("enemies"):
		var hp: float = float(e.get("hp")) if e.get("hp") != null else 0.0
		if hp > 0.0:
			alive_with_hp += 1
	if alive_with_hp == 0 and fails.is_empty():
		fails.append("no enemies alive at wave end")
	# --- заклинания: нажатие кнопки -> прицел -> пауза (сторож) -> каст ---
	var sc = main.get("spell_controller")
	if sc == null:
		fails.append("spell_controller missing")
	else:
		sc.add_core_energy(999.0)
		sc.hud.equipped_spell_id = "spell_1"
		sc.trigger_hotkey_toggle()
		await _wait_ms(200)
		if not sc.is_aiming:
			fails.append("spell aiming did not start (blocked=%s)"
					% str(sc.hud._is_battle_blocked()))
		else:
			# пауза в момент прицеливания: _PauseAimWatchdog (PROCESS_MODE_ALWAYS)
			# обязан снять прицел; раньше здесь падал _is_battle_blocked
			paused = true
			await _wait_ms(400)
			if sc.is_aiming:
				fails.append("pause watchdog did not cancel aiming")
			paused = false
			await _wait_ms(150)
		# полный каст заклинания
		if not sc.is_aiming:
			sc.trigger_hotkey_toggle()
			await _wait_ms(200)
		if sc.is_aiming:
			var ground = main.map_node.get_node("Ground")
			var target: Vector2 = ground.map_to_local(Vector2i(5, 7))
			var energy_before: float = sc.core_energy
			sc.hud._commit_cast(target)
			await _wait_ms(300)
			if sc.hud.cooldown_left <= 0.0:
				fails.append("spell cast: cooldown not started")
			if sc.core_energy >= energy_before:
				fails.append("spell cast: energy not spent (%.0f -> %.0f)"
						% [energy_before, sc.core_energy])
		else:
			fails.append("spell cast: could not re-enter aiming")
	# поражение: массовый урон базе
	main.on_base_damage(1000000)
	await _wait_ms(500)
	if gs.base_health != 0:
		fails.append("base health not zero after fatal hit (hp=%d)" % gs.base_health)
	print("PLAY_PROBE: towers=%d waves_run=%d spawned=%d alive=%d money=%.0f base_hp=%d"
			% [built, WAVES_TO_RUN, spawned_total, alive_with_hp, money_now, gs.base_health])
	var exit_code := 0 if fails.is_empty() else 1
	# Stop the scene before quitting. Active enemies and projectile effects own
	# scenes/resources; leaving them alive makes Godot report shutdown leaks.
	paused = false
	if is_instance_valid(main):
		# Let already created tower cooldowns finish before freeing the scene;
		# otherwise their pending coroutines retain nodes and resources.
		Engine.time_scale = 50.0
		await create_timer(0.5, true, false, true).timeout
		Engine.time_scale = 1.0
	if is_instance_valid(main):
		main.queue_free()
	elif is_instance_valid(current_scene):
		current_scene.queue_free()
	await process_frame
	await process_frame
	# Let queued deletion and short effect timers finish before engine teardown.
	await create_timer(2.0).timeout
	if fails.is_empty():
		print("PLAY_PROBE OK")
	else:
		for f in fails:
			print("PROBE FAIL: " + f)
	quit(exit_code)

func _setup() -> void:
	var game_session: Node = root.get_node("GameSession")
	game_session.game_mode = _GC.GameMode.CAMPAIGN
	game_session.set("current_level", 1)
	game_session.current_money_in_game_session = MONEY
	root.get_node("AudioManager").set("music_volume_db", -80.0)
	root.get_node("AudioManager").set("sfx_volume_db", -80.0)
	change_scene_to_file("res://Scenes/UI/GameScene.tscn")
	await _wait_ms(5000)

func _pick_valid_tile(main) -> bool:
	var excl = main.map_node.get_node("TowerExlusion")
	for x in range(2, 9):
		for y in range(6, 10):
			var cell := Vector2i(x, y)
			if excl.get_cell_source_id(cell) != -1:
				continue
			var ground = main.map_node.get_node("Ground")
			if ground.get_cell_source_id(cell) != -1:
				_tile = cell
				_loc = excl.map_to_local(cell)
				main.build_controller.build_tile = _tile
				main.build_controller.build_valid = true
				main.build_controller.build_location = _loc
				return true
	return false

func _build_towers(main, fails) -> bool:
	for i in 2:
		var tower_type := "Turret_2" if i == 0 else "Turret_5"
		main.build_controller.initiate_build_mode(tower_type, i + 1)
		if not await _wait_ms(150):
			fails.append("timeout before tower %d build" % i)
			return false
		# GameScene._process пересчитывает build_valid от мыши (в headless мышь
		# вне карты) — пересстанавливаем валидное состояние в том же кадре, что и verify
		main.build_controller.build_tile = _tile
		main.build_controller.build_location = _loc
		main.build_controller.build_valid = true
		# verify_and_build не возвращает успех — фиксируем по приросту башен
		var layer = main.map_node.get_node("Turret")
		var before: int = layer.get_child_count()
		main.build_controller.verify_and_build()
		await _wait_ms(100)
		if layer.get_child_count() <= before:
			fails.append("tower %d (%s): build failed (valid=%s money=%.0f)"
					% [i, tower_type, str(main.build_controller.build_valid),
					float(root.get_node("GameSession").current_money_in_game_session)])
			return false
		main.build_controller.cancel_build_mode()
		if not await _wait_ms(250):
			fails.append("timeout after tower %d build" % i)
			return false
	return true

func _wait_ms(ms: int) -> bool:
	var timer := create_timer(ms / 1000.0)
	await timer.timeout
	return true
