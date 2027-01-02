extends SceneTree

const _GC := preload("res://Systems/GameConstants.gd")
const _SRT := preload("res://Systems/SkinRenderTextures.gd")
const _TLA := preload("res://Scenes/Turrets/TowerLevelAssets.gd")
const _CAT := preload("res://Systems/SkinCatalog.gd")
const _SS := preload("res://Systems/SkinService.gd")
const MONEY := 50000

var _fails: Array = []
var _main: Node = null
var _gs: Node = null

func _init() -> void:
	_run.call_deferred()

func _check(cond: bool, msg: String) -> void:
	print(("OK   " if cond else "FAIL ") + msg)
	if not cond:
		_fails.append(msg)

func _finish() -> void:
	print("ENGINEER_PROBE4: ", "OK" if _fails.is_empty() else "FAIL")
	for f in _fails:
		print("PROBE FAIL: ", f)
	quit(0 if _fails.is_empty() else 1)

func _run() -> void:
	await process_frame
	await _setup()
	_gs = root.get_node_or_null("GameSession")
	_main = root.get_node_or_null("GameScene")
	if _gs == null or _main == null:
		print("PROBE FAIL: main nodes missing")
		quit(1)
		return
	var excl = _main.map_node.get_node("TowerExlusion")
	var ground = _main.map_node.get_node("Ground")
	var picked: Dictionary = _pick_tile(_main, {})
	if picked.is_empty():
		print("PROBE FAIL: no tile for A")
		quit(1)
		return
	var eng_a: Node = await _build_engineer(picked["cell"], picked["loc"])
	if eng_a == null:
		print("PROBE FAIL: engineer A build failed")
		quit(1)
		return
	eng_a.set("mastery_chanse_crit", -100.0)
	_check(true, "engineer A built at " + str(picked["cell"]))

	print("=== P1 real 30s lifetime ===")
	var t_first: Node = await _force_one(eng_a)
	_check(t_first != null, "P1 turretlet spawned")
	if t_first != null:
		eng_a.set("_build_accum", -1000.0)
		var cell1: Vector2i = t_first.get("bound_excl_cell")
		Engine.time_scale = 4.0
		await create_timer(29.0).timeout
		var alive29: bool = is_instance_valid(t_first)
		var ll: float = float(t_first.get("life_left")) if alive29 else -1.0
		print("  at 29s: valid=", alive29, " life_left=", ll)
		_check(alive29 and ll > 0.0 and ll < 3.5, "P1 still alive at 29 sim-s")
		await create_timer(2.5).timeout
		Engine.time_scale = 1.0
		_check(not is_instance_valid(t_first), "P1 expired by real 30s lifetime")
		_check(excl.get_cell_source_id(cell1) == -1, "P1 cell freed after lifetime expiry")
		eng_a.set("_build_accum", 0.0)

	print("=== P2 edge of map ===")
	var edge_pick: Dictionary = _pick_tile(_main, {"border_only": true})
	if edge_pick.is_empty():
		edge_pick = _pick_tile(_main, {"border_dist_max": 1})
		print("  (no strict border cell free; using near-border)")
	var eng_c: Node = null
	if not edge_pick.is_empty():
		eng_c = await _build_engineer(edge_pick["cell"], edge_pick["loc"])
	_check(eng_c != null, "P2 edge engineer built at " + str(edge_pick.get("cell", Vector2i(-1, -1))))
	if eng_c != null:
		print("  eng_c grid cell=", eng_c.call("get_grid_cell_coords"), " pos=", eng_c.position)
	if eng_c != null:
		var tc: Node = await _force_one(eng_c)
		_check(tc != null, "P2 turretlet spawned from edge engineer")
		if tc != null:
			var rect: Rect2i = ground.get_used_rect()
			var tccell: Vector2i = tc.get("bound_excl_cell")
			_check(rect.grow(1).has_point(tccell), "P2 turretlet cell inside map rect: " + str(tccell) + " rect=" + str(rect))
			var tc_ref: Node = tc
			eng_c.queue_free()
			await _wait_ms(500)
			_check(not is_instance_valid(tc_ref), "P2 turretlet dismantled with edge engineer")
			_check(excl.get_cell_source_id(tccell) == -1, "P2 turretlet cell freed")

	print("=== P3 two engineers ===")
	await _expire_all(eng_a)
	eng_a.set("_build_accum", -1000.0)
	var a_cell: Vector2i = eng_a.get_grid_cell_coords()
	var b_pick: Dictionary = _pick_tile(_main, {"manh_from": a_cell, "manh_min": 2, "manh_max": 4})
	var eng_b: Node = null
	if not b_pick.is_empty():
		eng_b = await _build_engineer(b_pick["cell"], b_pick["loc"])
	_check(eng_b != null, "P3 second engineer built at " + str(b_pick.get("cell", Vector2i(-1, -1))))
	if eng_b != null:
		var a1: Node = await _force_one(eng_a)
		eng_a.set("_build_accum", -1000.0)
		var a2: Node = await _force_one(eng_a)
		eng_a.set("_build_accum", -1000.0)
		var b1: Node = await _force_one(eng_b)
		eng_b.set("_build_accum", -1000.0)
		var b2: Node = await _force_one(eng_b)
		eng_b.set("_build_accum", -1000.0)
		_check(a1 != null and a2 != null and b1 != null and b2 != null, "P3 both engineers spawned 2 turretlets")
		if a1 != null and a2 != null and b1 != null and b2 != null:
			var cells: Array = [a1.get("bound_excl_cell"), a2.get("bound_excl_cell"), b1.get("bound_excl_cell"), b2.get("bound_excl_cell")]
			var uniq: Dictionary = {}
			for c in cells:
				uniq[c] = true
			_check(uniq.size() == 4, "P3 all 4 turretlet cells distinct: " + str(cells))
			var all_marked: bool = true
			for c in cells:
				if excl.get_cell_source_id(c) == -1:
					all_marked = false
			_check(all_marked, "P3 all turretlet cells marked in exclusion")
			await _screenshot("/tmp/work/engineer_p4_two.png")

	print("=== P4 skins in battle ===")
	var sprite := eng_a.get_node_or_null("Turret") as Sprite2D
	_check(sprite != null, "P4 engineer sprite exists")
	if sprite != null:
		eng_a.set("current_lvl", 9)
		eng_a.call("apply_level_and_gift_stats")
		eng_a.set("is_opponent", true)
		eng_a.call("set_remote_skin", "promo_cosmic_crystal")
		eng_a.call("_update_tower_appearance")
		var art9: Texture2D = load("res://Assets/TowerSkins/turret_23/promo_cosmic_crystal/stage_09.png") as Texture2D
		var expected9: Texture2D = _SRT.battle_texture("Turret_23T1", "promo_cosmic_crystal", art9)
		_check(sprite.texture == expected9, "P4 promo stage_09 texture in battle at lvl10")
		print("  battle texture size=", sprite.texture.get_size())
		await _screenshot("/tmp/work/engineer_p4_skin.png")
		eng_a.set("current_lvl", 3)
		eng_a.call("apply_level_and_gift_stats")
		eng_a.call("set_remote_skin", "xp1")
		eng_a.call("_update_tower_appearance")
		var xp_stage: int = int((_TLA.LEVEL_TO_STAGE as Array)[3])
		var xp_art: Texture2D = load("res://Assets/TowerSkins/turret_23/xp1/stage_%02d.png" % (xp_stage + 1)) as Texture2D
		var expected_xp: Texture2D = _SRT.battle_texture("Turret_23T1", "xp1", xp_art)
		_check(sprite.texture == expected_xp, "P4 xp1 stage for lvl4 (stage idx=" + str(xp_stage) + ")")
		eng_a.set("current_lvl", 0)
		eng_a.call("apply_level_and_gift_stats")
		eng_a.call("set_remote_skin", "skin_02")
		eng_a.call("_update_tower_appearance")
		var art_s1: Texture2D = load("res://Assets/TowerSkins/turret_23/skin_02/stage_01.png") as Texture2D
		var expected_s1: Texture2D = _SRT.battle_texture("Turret_23T1", "skin_02", art_s1)
		_check(sprite.texture == expected_s1, "P4 skin_02 stage_01 in battle at lvl1")
		eng_a.set("is_opponent", false)
		eng_a.call("apply_level_and_gift_stats")
		eng_a.call("_update_tower_appearance")
		var sel_skin: String = _SS.selected("Turret_23T1")
		var sel_def: Dictionary = _CAT.get_skin("Turret_23T1", sel_skin)
		var sel_art: Array = sel_def.get("art", [])
		print("  selected skin after restore=", sel_skin, " art=", sel_art.size())
		if sel_art.size() > 0:
			var st0: int = int((_TLA.LEVEL_TO_STAGE as Array)[0])
			var exp_restore: Texture2D = _SRT.battle_texture("Turret_23T1", sel_skin, sel_art[st0] as Texture2D)
			_check(sprite.texture == exp_restore, "P4 appearance restored to selected skin")
		else:
			var def_art0: Texture2D = load("res://Assets/TowerSkins/turret_23/default/stage_01.png") as Texture2D
			var exp_def0: Texture2D = _SRT.battle_texture("Turret_23T1", "default", def_art0)
			_check(sprite.texture == exp_def0, "P4 default stage_01 restored (battle_texture identity)")

	print("=== P5 live upgrade ===")
	if is_instance_valid(eng_a):
		eng_a.queue_free()
		await _wait_ms(400)
	if eng_b != null and is_instance_valid(eng_b):
		eng_b.queue_free()
		await _wait_ms(300)
	eng_b = null
	var repick: Dictionary = _pick_tile(_main, {"ignore_border": true})
	eng_a = await _build_engineer(repick["cell"], repick["loc"])
	_check(eng_a != null, "P5 fresh engineer built at " + str(repick.get("cell", Vector2i(-1, -1))))
	if eng_a != null:
		eng_a.set("mastery_chanse_crit", -100.0)
	var tt1: Node = await _force_one(eng_a)
	eng_a.set("_build_accum", -1000.0)
	if tt1 != null:
		tt1.set("_fire_cooldown", 999.0)
	_check(tt1 != null, "P5 turretlet spawned at L1")
	var grunt: Node = null
	if tt1 != null:
		grunt = _spawn_on_path("res://Scenes/Enemies/Enemy_1.tscn", "Enemy_1", 0, (tt1 as Node2D).global_position)
	if grunt != null and tt1 != null:
		_freeze(grunt)
		await physics_frame
		await physics_frame
		if is_instance_valid(grunt):
			_teleport_enemy(grunt, (tt1 as Node2D).global_position)
			await physics_frame
			await physics_frame
			print("  P5 grunt valid=", is_instance_valid(grunt), " dist_to_tt1=", ((grunt as Node2D).global_position.distance_to((tt1 as Node2D).global_position) if is_instance_valid(grunt) else -1.0))
		if is_instance_valid(grunt):
			grunt.set("hp", 100000.0)
		if is_instance_valid(tt1):
			tt1.set("_fire_cooldown", 0.0)
		var hp1: float = float(grunt.get("hp")) if is_instance_valid(grunt) else 0.0
		var sh1: int = int(tt1.get("shots_left"))
		var f1: bool = await _wait_shot(tt1, sh1, grunt, 4000)
		var drop1: float = hp1 - (float(grunt.get("hp")) if is_instance_valid(grunt) else 0.0)
		print("  P5 L1: fired=", f1, " drop1=", drop1, " eng_damage=", eng_a.get("damage"))
		_check(f1 and is_equal_approx(drop1, 18.0), "P5 L1 shot = 18.0, got " + str(drop1))
		var shots_after1: int = int(tt1.get("shots_left")) if is_instance_valid(tt1) else -1
		var us: Node = eng_a.get("upgrade_system")
		_gs.current_money_in_game_session = MONEY
		var money_before: float = float(_gs.current_money_in_game_session)
		us.call("upgrade")
		await _wait_ms(200)
		_check(int(eng_a.get("current_lvl")) == 1 and is_equal_approx(float(eng_a.get("damage")), 50.9), "P5 upgraded to L2: lvl=" + str(eng_a.get("current_lvl")) + " damage=" + str(eng_a.get("damage")))
		_check(float(_gs.current_money_in_game_session) < money_before, "P5 upgrade charged money")
		_check(is_instance_valid(tt1) and int(tt1.get("shots_left")) == shots_after1, "P5 existing turretlet shots unchanged by upgrade")
		tt1.set("_fire_cooldown", 0.0)
		var hp2: float = float(grunt.get("hp"))
		var sh2: int = int(tt1.get("shots_left"))
		var f2: bool = await _wait_shot(tt1, sh2, grunt, 4000)
		var drop2: float = hp2 - float(grunt.get("hp"))
		_check(f2 and is_equal_approx(drop2, 20.36), "P5 L2 shot = 40% of 50.9 = 20.36, got " + str(drop2))
		var ups: int = 0
		while int(eng_a.get("current_lvl")) < 9 and ups < 12:
			us.call("upgrade")
			ups += 1
			await _wait_ms(150)
		_check(int(eng_a.get("current_lvl")) == 9, "P5 upgraded to L10, lvl=" + str(eng_a.get("current_lvl")))
		_check(is_equal_approx(float(eng_a.get("damage")), 135.2), "P5 L10 damage = 135.2, got=" + str(eng_a.get("damage")))
		await _expire_all(eng_a)
		var tt2: Node = await _force_one(eng_a)
		eng_a.set("_build_accum", -1000.0)
		_check(tt2 != null and int(tt2.get("shots_left")) == 19, "P5 new turretlet at L10 has 19 shots, got=" + str(tt2.get("shots_left") if tt2 != null else -1))
		if tt2 != null:
			var ability_arr: Array = eng_a.get("ability")
			var am: Node = root.get_node("AudioManager")
			var expect_siege: bool = ability_arr.size() > 2 and bool(am.call("to_bool", ability_arr[2]))
			_check(bool(tt2.get("is_siege")) == expect_siege, "P5 siege flag matches ability[2]=" + str(expect_siege))
		else:
			tt2 = null

	print("=== P6 build preview blocking ===")
	var tt_alive: Node = null
	for t in eng_a.get("_turrets"):
		if is_instance_valid(t):
			tt_alive = t
	_check(tt_alive != null, "P6 turretlet present for preview test")
	if tt_alive != null:
		_main.build_controller.initiate_build_mode("Turret_1T1", 1)
		await _wait_ms(250)
		var tcell: Vector2i = tt_alive.get("bound_excl_cell")
		var world: Vector2 = excl.to_global(excl.map_to_local(tcell))
		var screen_pos: Vector2 = root.get_canvas_transform() * world
		Input.warp_mouse(screen_pos)
		await process_frame
		await process_frame
		print("  mouse global=", _main.get_global_mouse_position(), " target=", world)
		_main.build_controller.update_tower_preview()
		_check(_main.build_controller.build_valid == false, "P6 preview invalid on turretlet cell " + str(tcell))
		var free_cell := Vector2i(-1, -1)
		var ground2 = _main.map_node.get_node("Ground")
		for x in range(0, 16):
			for y in range(0, 12):
				var c := Vector2i(x, y)
				if excl.get_cell_source_id(c) == -1 and ground2.get_cell_source_id(c) != -1:
					free_cell = c
					break
			if free_cell != Vector2i(-1, -1):
				break
		_check(free_cell != Vector2i(-1, -1), "P6 found free cell " + str(free_cell))
		if free_cell != Vector2i(-1, -1):
			var world2: Vector2 = excl.to_global(excl.map_to_local(free_cell))
			Input.warp_mouse(root.get_canvas_transform() * world2)
			await process_frame
			await process_frame
			_main.build_controller.update_tower_preview()
			_check(_main.build_controller.build_valid == true, "P6 preview valid on free cell, tile=" + str(_main.build_controller.build_tile))
		_main.build_controller.cancel_build_mode()

	print("=== P7 soak ===")
	if eng_b != null and is_instance_valid(eng_b):
		eng_b.queue_free()
		await _wait_ms(500)
	eng_a.set("_build_accum", 0.0)
	_purge_except([])
	var soak_state: Dictionary = {"shots_last": {}, "instances": {}, "shots_fired": 0, "violations": 0}
	Engine.time_scale = 3.0
	_main.wave_controller.start_next_wave()
	for i in range(48):
		await create_timer(0.5).timeout
		if i == 8 or i == 20 or i == 32:
			var near_info: Dictionary = _best_path_near((eng_a as Node2D).global_position)
			if not near_info.is_empty():
				_spawn_at_offset("res://Scenes/Enemies/Enemy_1.tscn", "Enemy_1", 0, near_info["path"], float(near_info["off"]) - 250.0)
		_soak_sample(eng_a, excl, soak_state)
		if i == 16:
			await _screenshot("/tmp/work/engineer_p4_soak.png")
	Engine.time_scale = 1.0
	print("  soak: instances=", soak_state["instances"].size(), " shots_fired=", soak_state["shots_fired"], " violations=", soak_state["violations"])
	_check(int(soak_state["violations"]) == 0, "P7 soak invariants hold (cells marked/unique, shots & life in bounds, count <= max)")
	_check((soak_state["instances"] as Dictionary).size() >= 3, "P7 turretlets respawned during soak")
	_check(int(soak_state["shots_fired"]) >= 8, "P7 turretlets fired during soak: " + str(soak_state["shots_fired"]))
	_check(is_instance_valid(eng_a), "P7 engineer still alive after soak")

	_finish()

func _soak_sample(eng: Node, excl: TileMapLayer, state: Dictionary) -> void:
	var layer: Node = eng.get_parent()
	var tower_cells: Dictionary = {}
	for child in layer.get_children():
		if is_instance_valid(child) and child.has_method("get_grid_cell_coords"):
			tower_cells[child.call("get_grid_cell_coords")] = true
	var turrets: Array = eng.get("_turrets")
	if turrets.size() > int(eng.call("get_max_turrets")):
		state["violations"] = int(state["violations"]) + 1
		print("  VIOLATION: turret count ", turrets.size(), " > max")
	var cells_seen: Dictionary = {}
	var shots_last: Dictionary = state["shots_last"]
	var instances: Dictionary = state["instances"]
	for t in turrets:
		if not is_instance_valid(t):
			state["violations"] = int(state["violations"]) + 1
			print("  VIOLATION: freed turretlet in list")
			continue
		var tid: int = t.get_instance_id()
		instances[tid] = true
		var cell: Vector2i = t.get("bound_excl_cell")
		if cells_seen.has(cell):
			state["violations"] = int(state["violations"]) + 1
			print("  VIOLATION: duplicate turretlet cell ", cell)
		cells_seen[cell] = tid
		if excl.get_cell_source_id(cell) == -1:
			state["violations"] = int(state["violations"]) + 1
			print("  VIOLATION: turretlet cell not marked ", cell)
		if tower_cells.has(cell):
			state["violations"] = int(state["violations"]) + 1
			print("  VIOLATION: turretlet on tower cell ", cell)
		var sl: int = int(t.get("shots_left"))
		var ll: float = float(t.get("life_left"))
		if sl < 0 or sl > 40:
			state["violations"] = int(state["violations"]) + 1
			print("  VIOLATION: shots_left=", sl)
		if ll < -0.05 or ll > 30.05:
			state["violations"] = int(state["violations"]) + 1
			print("  VIOLATION: life_left=", ll)
		if shots_last.has(tid):
			var prev: int = int(shots_last[tid])
			if sl < prev:
				state["shots_fired"] = int(state["shots_fired"]) + (prev - sl)
		shots_last[tid] = sl

func _screenshot(path: String) -> void:
	await RenderingServer.frame_post_draw
	var img: Image = root.get_texture().get_image()
	if img != null:
		img.save_png(path)
		print("screenshot ", path)

func _freeze(e) -> void:
	if not is_instance_valid(e):
		return
	e.set("speed", 0.0)
	e.set("current_speed", 0.0)
	e.set("duration_speed_mod", 0)

func _purge_except(keeps: Array) -> void:
	for e in get_nodes_in_group("enemies"):
		if is_instance_valid(e) and not keeps.has(e) and not bool(e.get("is_spectator_enemy")):
			e.queue_free()

func _teleport_enemy(e: Node, world_pos: Vector2) -> void:
	if not is_instance_valid(e):
		return
	var p := e.get_parent() as Path2D
	if p == null or p.curve == null:
		return
	var off: float = clampf(p.curve.get_closest_offset(p.to_local(world_pos)), 1.0, maxf(1.0, p.curve.get_baked_length() - 2.0))
	e.set("progress", off)

func _best_path_near(near_pos: Vector2) -> Dictionary:
	var path_root: Node = _main.map_node.get_node_or_null("Path")
	if path_root == null:
		return {}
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
		return {}
	return {"path": best_path, "off": best_off}

func _spawn_at_offset(scene_path: String, ename: String, eid: int, path2d: Path2D, off: float) -> Node:
	var scene: PackedScene = load(scene_path) as PackedScene
	if scene == null:
		return null
	var e: Node = scene.instantiate()
	e.set("names", ename)
	e.set("id", eid)
	e.set("duration_speed_mod", 0)
	e.set_meta("spawn_wave", 1)
	path2d.add_child(e)
	var blen: float = path2d.curve.get_baked_length()
	e.set("progress", clampf(off, 1.0, maxf(1.0, blen - 2.0)))
	return e

func _spawn_on_path(scene_path: String, ename: String, eid: int, near_pos: Vector2) -> Node:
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
	best_path.add_child(e)
	var blen: float = best_path.curve.get_baked_length()
	best_off = clampf(best_off, 1.0, maxf(1.0, blen - 2.0))
	e.set("progress", best_off)
	return e

func _force_one(tower) -> Node:
	if not is_instance_valid(tower):
		return null
	var before: Array = (tower.get("_turrets") as Array).duplicate()
	tower.set("_build_accum", 99.0)
	var ok: bool = await _wait_until(func() -> bool:
		for t in tower.get("_turrets"):
			if not before.has(t) and is_instance_valid(t):
				return true
		return false, 6000)
	if not ok:
		return null
	for t in tower.get("_turrets"):
		if not before.has(t) and is_instance_valid(t):
			return t
	return null

func _expire_all(tower) -> void:
	if not is_instance_valid(tower):
		return
	for t in (tower.get("_turrets") as Array).duplicate():
		if is_instance_valid(t):
			t.set("life_left", 0.05)
	await _wait_until(func() -> bool: return (tower.get("_turrets") as Array).is_empty(), 4000)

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

func _build_engineer(tile: Vector2i, loc: Vector2) -> Node:
	_gs.current_money_in_game_session = MONEY
	var layer = _main.map_node.get_node("Turret")
	var before_ids: Dictionary = {}
	for child in layer.get_children():
		before_ids[child.get_instance_id()] = true
	_main.build_controller.initiate_build_mode("Turret_23", 1)
	await _wait_ms(300)
	_main.build_controller.build_tile = tile
	_main.build_controller.build_location = loc
	_main.build_controller.build_valid = true
	_main.build_controller.verify_and_build()
	await _wait_ms(500)
	_main.build_controller.cancel_build_mode()
	var found: Node = null
	for child in layer.get_children():
		if not before_ids.has(child.get_instance_id()) and child.get_script() != null and str(child.get_script().resource_path) == "res://Scenes/Turrets/EngineerTower.gd":
			found = child
	print("  build at ", tile, " -> found=", (found.name if found != null else "NULL"), " layer_children=", layer.get_child_count(), " money=", _gs.current_money_in_game_session)
	return found

func _pick_tile(main: Node, opts: Dictionary) -> Dictionary:
	var excl = main.map_node.get_node("TowerExlusion")
	var ground = main.map_node.get_node("Ground")
	var path_root: Node = main.map_node.get_node_or_null("Path")
	var rect: Rect2i = ground.get_used_rect()
	var samples: Array = []
	if path_root != null:
		for p in path_root.get_children():
			if p is Path2D and (p as Path2D).curve != null:
				for bp in (p as Path2D).curve.get_baked_points():
					samples.append((p as Path2D).to_global(bp))
	var manh_from: Variant = opts.get("manh_from", null)
	var manh_min: int = int(opts.get("manh_min", 0))
	var manh_max: int = int(opts.get("manh_max", 999))
	var border_only: bool = bool(opts.get("border_only", false))
	var border_max: int = int(opts.get("border_dist_max", 999))
	var best: Dictionary = {}
	var best_key: Array = []
	for x in range(rect.position.x, rect.end.x):
		for y in range(rect.position.y, rect.end.y):
			var cell := Vector2i(x, y)
			if excl.get_cell_source_id(cell) != -1:
				continue
			if ground.get_cell_source_id(cell) == -1:
				continue
			var manh: int = 0
			if manh_from != null:
				var fc: Vector2i = manh_from
				manh = absi(cell.x - fc.x) + absi(cell.y - fc.y)
				if manh < manh_min or manh > manh_max:
					continue
			var border_dist: int = mini(mini(cell.x - rect.position.x, rect.end.x - 1 - cell.x), mini(cell.y - rect.position.y, rect.end.y - 1 - cell.y))
			if border_only and border_dist != 0:
				continue
			if border_dist > border_max:
				continue
			var gp: Vector2 = excl.to_global(excl.map_to_local(cell))
			var dmin: float = 1e18
			for s in samples:
				var d: float = gp.distance_to(s)
				if d < dmin:
					dmin = d
			var key: Array = [0, dmin, manh] if bool(opts.get("ignore_border", false)) else [border_dist, dmin, manh]
			if best.is_empty() or _key_less(key, best_key):
				best_key = key
				best = {"cell": cell, "loc": excl.map_to_local(cell)}
	return best

func _key_less(a: Array, b: Array) -> bool:
	for i in range(mini(a.size(), b.size())):
		if float(a[i]) < float(b[i]) - 0.001:
			return true
		if float(a[i]) > float(b[i]) + 0.001:
			return false
	return false

func _setup() -> void:
	var game_session: Node = root.get_node("GameSession")
	game_session.game_mode = _GC.GameMode.CAMPAIGN
	game_session.set("current_level", 1)
	game_session.current_money_in_game_session = MONEY
	root.get_node("AudioManager").set("music_volume_db", -80.0)
	root.get_node("AudioManager").set("sfx_volume_db", -80.0)
	change_scene_to_file("res://Scenes/UI/GameScene.tscn")
	await _wait_ms(5000)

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
