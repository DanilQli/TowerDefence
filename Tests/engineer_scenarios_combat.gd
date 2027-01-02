extends SceneTree

const _GC := preload("res://Systems/GameConstants.gd")
const MONEY := 9000
const SHOT1 := "/tmp/work/engineer_p3a.png"

var _tile := Vector2i.ZERO
var _loc := Vector2.ZERO
var _fails: Array = []
var _main: Node = null
var _tower: Node = null

func _init() -> void:
	_run.call_deferred()

func _check(cond: bool, msg: String) -> void:
	print(("OK   " if cond else "FAIL ") + msg)
	if not cond:
		_fails.append(msg)

func _finish() -> void:
	print("ENGINEER_PROBE3: ", "OK" if _fails.is_empty() else "FAIL")
	for f in _fails:
		print("PROBE FAIL: ", f)
	quit(0 if _fails.is_empty() else 1)

func _run() -> void:
	await process_frame
	await _setup()
	var gs: Node = root.get_node_or_null("GameSession")
	_main = root.get_node_or_null("GameScene")
	if gs == null or _main == null:
		print("PROBE FAIL: main nodes missing")
		quit(1)
		return
	if not _pick_valid_tile(_main):
		print("PROBE FAIL: no tile")
		quit(1)
		return
	_tower = await _build_engineer(_main, gs, _tile, _loc)
	if _tower == null:
		print("PROBE FAIL: engineer build failed")
		quit(1)
		return
	_tower.set("mastery_chanse_crit", -100.0)
	_main.wave_controller.start_next_wave()
	await _wait_ms(1800)
	var t1: Node = await _force_one(_tower)
	_check(t1 != null, "turretlet spawned for combat scenarios")
	if t1 == null:
		_finish()
		return

	print("=== S1 cooldown ===")
	var e1: Node = await _place_near(t1)
	_check(e1 != null, "S1 target placed")
	if e1 != null:
		_freeze(e1)
		e1.set("hp", 100000.0)
		t1.set("_fire_cooldown", 0.0)
		var frames: int = 0
		var stamps: Array = []
		var last_shots: int = int(t1.get("shots_left"))
		var hp_start: float = float(e1.get("hp"))
		while stamps.size() < 4 and frames < 60 * 12:
			await physics_frame
			frames += 1
			_purge_others(e1)
			if is_instance_valid(t1):
				var s: int = int(t1.get("shots_left"))
				if s < last_shots:
					stamps.append(frames)
					last_shots = s
		_check(stamps.size() >= 4, "S1 recorded 4 shots, got " + str(stamps.size()))
		if stamps.size() >= 4:
			var intervals_ok: bool = true
			for i in range(1, 4):
				var iv: float = float(stamps[i] - stamps[i - 1]) / 60.0
				print("  interval ", i, " = ", iv, " s")
				if iv < 1.05 or iv > 1.65:
					intervals_ok = false
			_check(intervals_ok, "S1 shot intervals ~= rof 1.35s")
			var drop4: float = hp_start - float(e1.get("hp"))
			_check(is_equal_approx(drop4, 72.0), "S1 4 shots x 18.0 = 72, got " + str(drop4))

	print("=== S2 crit ===")
	if e1 != null and is_instance_valid(e1) and is_instance_valid(t1):
		_tower.set("mastery_chanse_crit", 10000.0)
		e1.set("hp", 100000.0)
		var pct: int = int(_tower.call("get_effective_crit_damage_pct"))
		var hp_b: float = float(e1.get("hp"))
		var sh_b: int = int(t1.get("shots_left"))
		var fired: bool = await _wait_shot(t1, sh_b, e1, 4000)
		_check(fired, "S2 crit shot fired")
		var drop: float = hp_b - float(e1.get("hp"))
		var expected: float = 18.0 * (1.0 + float(pct) / 100.0)
		print("  crit pct=", pct, " drop=", drop, " expected=", expected)
		_check(is_equal_approx(drop, expected), "S2 crit damage formula")
		_tower.set("mastery_chanse_crit", -100.0)

	print("=== S3 boss ===")
	if is_instance_valid(t1):
		_tower.set_meta("aegis_protected", true)
		_tower.set("mastery_damage_boss", 1.5)
		var boss: Node = _spawn_on_path("res://Scenes/EnemiesBoss/Enemy_boss_1.tscn", "BOSS_1", 0, (t1 as Node2D).global_position)
		_check(boss != null, "S3 boss instantiated")
		if boss != null:
			boss.set_meta("is_wave_boss", true)
			await physics_frame
			await physics_frame
			_freeze(boss)
			boss.set("hp", 200000.0)
			var hp_b2: float = float(boss.get("hp"))
			var sh_b2: int = int(t1.get("shots_left"))
			var fired2: bool = await _wait_shot(t1, sh_b2, boss, 5000)
			_check(fired2, "S3 boss shot fired")
			var drop2: float = hp_b2 - float(boss.get("hp"))
			print("  boss drop=", drop2, " expected=27.0")
			_check(is_equal_approx(drop2, 27.0), "S3 boss multiplier x1.5 applied (18*1.5=27)")
			boss.queue_free()
			await _wait_ms(200)
		_tower.set("mastery_damage_boss", 1.0)
		_tower.remove_meta("aegis_protected")

	print("=== S5 out of range ===")
	var reserve: Node = _spawn_on_path("res://Scenes/Enemies/Enemy_1.tscn", "Enemy_1", 0, (t1 as Node2D).global_position)
	_check(reserve != null, "S5 reserve enemy spawned")
	if reserve != null and is_instance_valid(t1):
		await physics_frame
		await physics_frame
		_freeze(reserve)
		reserve.set("hp", 100000.0)
		t1.set("_fire_cooldown", 999.0)
		reserve.set("progress", 2.0)
		await physics_frame
		await physics_frame
		var dist_far: float = (reserve as Node2D).global_position.distance_to((t1 as Node2D).global_position)
		var eff_r: float = _turret_eff_radius(t1)
		print("  far dist=", dist_far, " eff_r=", eff_r)
		_check(dist_far > eff_r + 20.0, "S5 far position really outside radius")
		var shots0: int = int(t1.get("shots_left"))
		t1.set("_fire_cooldown", 0.0)
		await _wait_sec_purge(2.0, [reserve])
		_check(int(t1.get("shots_left")) == shots0, "S5 no shots while target out of range")
		_teleport_enemy(reserve, (t1 as Node2D).global_position)
		await physics_frame
		await physics_frame
		var resumed: bool = await _wait_shot(t1, shots0, reserve, 3000)
		_check(resumed, "S5 firing resumed after target re-entered range")
		reserve.queue_free()
		await _wait_ms(150)
	print("=== S4 spectator ===")
	var spec: Node = _spawn_on_path("res://Scenes/Enemies/Enemy_1.tscn", "Enemy_1", 0, (t1 as Node2D).global_position, true)
	_check(spec != null, "S4 spectator enemy manufactured")
	if spec != null and is_instance_valid(t1):
		await physics_frame
		await physics_frame
		_freeze(spec)
		_purge_except([spec])
		_teleport_enemy(spec, (t1 as Node2D).global_position)
		await physics_frame
		await physics_frame
		var shots_s: int = int(t1.get("shots_left"))
		t1.set("_fire_cooldown", 0.0)
		var waited: int = 0
		while waited < 2200:
			_teleport_enemy(spec, (t1 as Node2D).global_position)
			_purge_except([spec])
			await _wait_ms(350)
			waited += 350
		var dist_spec: float = (spec as Node2D).global_position.distance_to((t1 as Node2D).global_position)
		print("  spectator dist at end=", dist_spec, " eff_r=", _turret_eff_radius(t1))
		_check(is_instance_valid(t1) and int(t1.get("shots_left")) == shots_s, "S4 spectator consumes no shots")
		_check(dist_spec < _turret_eff_radius(t1), "S4 spectator was inside radius during test")
		spec.queue_free()
		await _wait_ms(150)
	print("=== S6 kill & retarget ===")
	for tt in (_tower.get("_turrets") as Array).duplicate():
		if is_instance_valid(tt):
			tt.set("life_left", 0.05)
	await _wait_until(func() -> bool: return (_tower.get("_turrets") as Array).is_empty(), 3000)
	var t2: Node = await _force_one(_tower)
	_tower.set("_build_accum", -1000.0)
	_check(t2 != null, "S6 fresh turretlet")
	var enemy_a: Node = null
	var enemy_b: Node = null
	if t2 != null:
		t2.set("_fire_cooldown", 999.0)
		enemy_a = _spawn_on_path("res://Scenes/Enemies/Enemy_1.tscn", "Enemy_1", 0, (t2 as Node2D).global_position)
		enemy_b = _spawn_on_path("res://Scenes/Enemies/Enemy_1.tscn", "Enemy_1", 0, (t2 as Node2D).global_position)
		_check(enemy_a != null and enemy_b != null, "S6 two enemies spawned")
	if enemy_a != null and enemy_b != null and t2 != null:
		await physics_frame
		print("  A after 1f: valid=", is_instance_valid(enemy_a), " prog=", (enemy_a.get("progress") if is_instance_valid(enemy_a) else -1.0), " ratio=", (enemy_a.get("progress_ratio") if is_instance_valid(enemy_a) else -1.0), " hp=", (enemy_a.get("hp") if is_instance_valid(enemy_a) else -1.0))
		await physics_frame
		if is_instance_valid(enemy_a) and is_instance_valid(enemy_b):
			_freeze(enemy_a)
			_freeze(enemy_b)
			enemy_a.set("hp", 5.0)
			enemy_b.set("hp", 100000.0)
			var path_a := enemy_a.get_parent() as Path2D
			var len_a: float = path_a.curve.get_baked_length()
			var off_a: float = path_a.curve.get_closest_offset(path_a.to_local((t2 as Node2D).global_position))
			enemy_a.set("progress", clampf(off_a + 12.0, 1.0, maxf(1.0, len_a - 2.0)))
			enemy_b.set("progress", clampf(off_a - 20.0, 1.0, maxf(1.0, len_a - 2.0)))
			await physics_frame
			await physics_frame
			print("  A prog=", enemy_a.get("progress"), " dist=", (enemy_a as Node2D).global_position.distance_to((t2 as Node2D).global_position), " B prog=", enemy_b.get("progress"), " dist=", (enemy_b as Node2D).global_position.distance_to((t2 as Node2D).global_position))
			_purge_except([enemy_a, enemy_b])
			var shots_k: int = int(t2.get("shots_left"))
			t2.set("_fire_cooldown", 0.0)
			var died: bool = await _wait_dead(enemy_a, [enemy_a, enemy_b], 6000)
			_check(died, "S6 low-hp enemy died from turretlet shot")
			_check(is_instance_valid(t2) and int(t2.get("shots_left")) == shots_k - 1, "S6 exactly one shot spent on kill, left=" + str(t2.get("shots_left") if is_instance_valid(t2) else -1))
			if is_instance_valid(enemy_b):
				var hp_bb: float = float(enemy_b.get("hp"))
				var retargeted: bool = await _wait_shot(t2, int(t2.get("shots_left")), enemy_b, 4000)
				_check(retargeted, "S6 turretlet retargeted next enemy")
				var drop_b: float = hp_bb - float(enemy_b.get("hp"))
				_check(is_equal_approx(drop_b, 18.0), "S6 next enemy took 18.0, got " + str(drop_b))
			await RenderingServer.frame_post_draw
			var img: Image = root.get_texture().get_image()
			if img != null:
				img.save_png(SHOT1)
				print("screenshot ", SHOT1)
		else:
			_check(false, "S6 enemies alive after spawn")
	print("=== S7 fortification radius ===")
	if t2 != null and is_instance_valid(t2) and enemy_b != null and is_instance_valid(enemy_b):
		_purge_others(enemy_b)
		_freeze(enemy_b)
		enemy_b.set("hp", 100000.0)
		_tower.set("ability", [false, false, false])
		_tower.set_meta("ability_choices_ui", {})
		_tower.set("current_lvl", 0)
		_tower.call("apply_level_and_gift_stats")
		var path_b := enemy_b.get_parent() as Path2D
		var eff_base: float = _turret_eff_radius(t2)
		var target_dist: float = eff_base * 1.1
		var off_band: float = _offset_at_dist(path_b, (t2 as Node2D).global_position, target_dist)
		enemy_b.set("progress", off_band)
		await physics_frame
		await physics_frame
		var d_band: float = (enemy_b as Node2D).global_position.distance_to((t2 as Node2D).global_position)
		print("  band dist=", d_band, " eff_base=", eff_base, " eff_fort=", eff_base * 1.2)
		t2.set("_fire_cooldown", 0.0)
		var shots_f: int = int(t2.get("shots_left"))
		await _wait_sec_purge(1.7, [enemy_b])
		_check(int(t2.get("shots_left")) == shots_f, "S7 no fire outside base radius")
		_tower.set("ability", [false, true, false])
		_tower.call("apply_level_and_gift_stats")
		_check(is_equal_approx(float(_tower.get("range")), 294.0), "S7 range with fortification = 294, got=" + str(_tower.get("range")))
		var fired_f: bool = await _wait_shot(t2, shots_f, enemy_b, 3000)
		_check(fired_f, "S7 fire inside fortified radius")
		_tower.set("ability", [false, false, false])
		_tower.call("apply_level_and_gift_stats")

	_finish()

func _turret_eff_radius(t: Node) -> float:
	var map_root: Node = _tower.call("_resolve_map_root")
	var scale: float = 1.0
	if map_root is Node2D:
		scale = absf((map_root as Node2D).global_scale.x)
	return 0.5 * float(_tower.call("get_turret_radius_stat")) * maxf(0.05, scale)

func _freeze(e) -> void:
	if not is_instance_valid(e):
		print("  _freeze: object already freed, skipped")
		return
	e.set("speed", 0.0)
	e.set("current_speed", 0.0)
	e.set("duration_speed_mod", 0)

func _purge_others(keep: Node) -> void:
	for e in get_nodes_in_group("enemies"):
		if is_instance_valid(e) and e != keep and not bool(e.get("is_spectator_enemy")):
			e.queue_free()

func _any_real_enemy() -> Node:
	for e in get_nodes_in_group("enemies"):
		if is_instance_valid(e) and not bool(e.get("is_spectator_enemy")) and float(e.get("hp")) > 0.0:
			return e
	return null

func _find_spectator(timeout_ms: int) -> Node:
	var waited: int = 0
	while waited < timeout_ms:
		for e in get_nodes_in_group("enemies"):
			if is_instance_valid(e) and bool(e.get("is_spectator_enemy")):
				return e
		await _wait_ms(400)
		waited += 400
	return null

func _teleport_enemy(e: Node, world_pos: Vector2) -> void:
	if not is_instance_valid(e):
		return
	var p := e.get_parent() as Path2D
	if p == null or p.curve == null:
		return
	var off: float = clampf(p.curve.get_closest_offset(p.to_local(world_pos)), 1.0, maxf(1.0, p.curve.get_baked_length() - 2.0))
	e.set("progress", off)

func _offset_at_dist(path2d: Path2D, from_pos: Vector2, target_dist: float) -> float:
	var curve: Curve2D = path2d.curve
	var total: float = curve.get_baked_length()
	var best_off: float = 0.0
	var best_err: float = 1.0e18
	var off: float = 0.0
	while off <= total:
		var pt: Vector2 = path2d.to_global(curve.sample_baked(off))
		var err: float = absf(pt.distance_to(from_pos) - target_dist)
		if err < best_err:
			best_err = err
			best_off = off
		off += 4.0
	return best_off

func _spawn_on_path(scene_path: String, ename: String, eid: int, near_pos: Vector2, spectator: bool = false) -> Node:
	var path_root: Node = _main.map_node.get_node_or_null("Path")
	if path_root == null:
		return null
	var best_path: Path2D = null
	var best_off: float = 0.0
	var best_d: float = 1.0e18
	for p in path_root.get_children():
		if p is Path2D and (p as Path2D).curve != null:
			var off: float = (p as Path2D).curve.get_closest_offset((p as Path2D).to_local(near_pos))
			var pt: Vector2 = (p as Path2D).to_global((p as Path2D).curve.sample_baked(off))
			var d: float = pt.distance_to(near_pos)
			if d < best_d:
				best_d = d
				best_path = p as Path2D
				best_off = off
	if best_path == null:
		return null
	var scene: PackedScene = load(scene_path) as PackedScene
	if scene == null:
		return null
	var e: Node = scene.instantiate()
	e.set("names", ename)
	e.set("id", eid)
	e.set("duration_speed_mod", 0)
	e.set_meta("spawn_wave", 1)
	if spectator:
		e.set("is_spectator_enemy", true)
	best_path.add_child(e)
	var blen: float = best_path.curve.get_baked_length()
	best_off = clampf(best_off, 1.0, maxf(1.0, blen - 2.0))
	print("  spawn_on_path: path=", best_path.name, " off=", best_off, " len=", blen, " dist=", best_d)
	e.set("progress", best_off)
	return e

func _place_near(turret: Node) -> Node:
	for attempt in 40:
		var e: Node = _any_real_enemy()
		if e != null and e.get_parent() is Path2D:
			_teleport_enemy(e, (turret as Node2D).global_position)
			await physics_frame
			await physics_frame
			return e
		await physics_frame
	return null

func _purge_except(keeps: Array) -> void:
	for e in get_nodes_in_group("enemies"):
		if is_instance_valid(e) and not keeps.has(e) and not bool(e.get("is_spectator_enemy")):
			e.queue_free()

func _wait_sec_purge(sec: float, keeps: Array) -> void:
	var frames: int = 0
	var target_frames: int = int(sec * 60.0)
	while frames < target_frames:
		await physics_frame
		frames += 1
		_purge_except(keeps)

func _wait_dead(e: Node, keeps: Array, timeout_ms: int) -> bool:
	var waited: int = 0
	while waited < timeout_ms:
		if not is_instance_valid(e):
			return true
		_purge_except(keeps)
		await physics_frame
		waited += 16
	return not is_instance_valid(e)

func _wait_shot(turret: Node, shots_before: int, keep: Node, timeout_ms: int) -> bool:
	var tid: int = turret.get_instance_id()
	var waited: int = 0
	while waited < timeout_ms:
		var o: Object = instance_from_id(tid)
		if o == null:
			return false
		if int(o.get("shots_left")) < shots_before:
			return true
		_purge_except([keep])
		await physics_frame
		waited += 16
	return false

func _force_one(tower: Node) -> Node:
	var before: Array = (tower.get("_turrets") as Array).duplicate()
	tower.set("_build_accum", 99.0)
	var ok: bool = await _wait_until(func() -> bool:
		for t in tower.get("_turrets"):
			if not before.has(t) and is_instance_valid(t):
				return true
		return false, 4000)
	if not ok:
		return null
	for t in tower.get("_turrets"):
		if not before.has(t) and is_instance_valid(t):
			return t
	return null

func _build_engineer(main: Node, gs: Node, tile: Vector2i, loc: Vector2) -> Node:
	gs.current_money_in_game_session = MONEY
	var layer = main.map_node.get_node("Turret")
	main.build_controller.initiate_build_mode("Turret_23", 1)
	await _wait_ms(300)
	main.build_controller.build_tile = tile
	main.build_controller.build_location = loc
	main.build_controller.build_valid = true
	main.build_controller.verify_and_build()
	await _wait_ms(500)
	main.build_controller.cancel_build_mode()
	var found: Node = null
	for child in layer.get_children():
		if str(child.name).begins_with("Turret_23"):
			found = child
	return found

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
	var ground = main.map_node.get_node("Ground")
	var path_root: Node = main.map_node.get_node_or_null("Path")
	var best_dist: float = 1e18
	var found: bool = false
	if path_root != null:
		var samples: Array = []
		for p in path_root.get_children():
			if p is Path2D and (p as Path2D).curve != null:
				for bp in (p as Path2D).curve.get_baked_points():
					samples.append((p as Path2D).to_global(bp))
		for x in range(0, 16):
			for y in range(0, 12):
				var cell := Vector2i(x, y)
				if excl.get_cell_source_id(cell) != -1:
					continue
				if ground.get_cell_source_id(cell) == -1:
					continue
				var gp: Vector2 = excl.to_global(excl.map_to_local(cell))
				var dmin: float = 1e18
				for s in samples:
					var d: float = gp.distance_to(s)
					if d < dmin:
						dmin = d
				if dmin < best_dist:
					best_dist = dmin
					_tile = cell
					_loc = excl.map_to_local(cell)
					found = true
	if found:
		main.build_controller.build_tile = _tile
		main.build_controller.build_valid = true
		main.build_controller.build_location = _loc
		return true
	return false

func _wait_until(cond: Callable, timeout_ms: int) -> bool:
	var waited: int = 0
	while waited < timeout_ms:
		if cond.call():
			return true
		await physics_frame
		waited += 16
	return cond.call()

func _wait_ms(ms: int) -> bool:
	var timer := create_timer(ms / 1000.0)
	await timer.timeout
	return true
