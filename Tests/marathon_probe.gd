extends SceneTree
## Длинный сквозной тест РЕАЛЬНОЙ игры (headless): настоящая сцена GameScene,
## четыре боя подряд настоящими игровыми путями (стройка, волны, заклинания,
## апгрейды, паузы, скорости, победа/поражение/выход/рестарт), между боями —
## магазин, скины, ежедневные подарки, языки, битый сейв; параллельно сеть
## ведёт себя как у игрока с фейковым токеном (живой гейт отвечает 401), а
## фейковый Firestore считает записи: автоматика не должна записать туда
## НИ РАЗУ за весь марафон. Инварианты сэмплируются каждые 0.25 с игрового
## времени: деньги/ресурсы не ниже нуля, HP врагов не NaN, сейв валиден.
## Запуск: godot --headless --path . -s Tests/marathon_probe.gd (exit 0 = ОК)

const _GC := preload("res://Systems/GameConstants.gd")

class FakeCollection:
	extends RefCounted
	var updates: int = 0
	var adds: int = 0
	var stored: Dictionary = {}
	var documents: Array[Node] = []

	func _document() -> Variant:
		var fields := {}
		for key in stored:
			fields[key] = Utilities.to_firebase_type(stored[key])
		var doc_script: Script = load("res://addons/godot-firebase/firestore/firestore_document.gd")
		var document = doc_script.new({"fields": fields, "name": "users/marathon_uid"})
		if document is Node:
			documents.append(document)
		return document

	func get_doc_with_error(_document_id: String, _from_cache: bool = false, _is_listener: bool = false) -> Dictionary:
		await Engine.get_main_loop().process_frame
		if stored.is_empty():
			return {"document": null, "error": {"code": 404, "status": "NOT_FOUND"}}
		return {"document": _document(), "error": {}}

	func get_doc(document_id: String, from_cache: bool = false, is_listener: bool = false) -> Variant:
		var response: Dictionary = await get_doc_with_error(document_id, from_cache, is_listener)
		return response.get("document", null)

	func add(_document_id: String, data: Dictionary = {}) -> Variant:
		adds += 1
		await Engine.get_main_loop().process_frame
		if not stored.is_empty():
			return null
		stored = data.duplicate(true)
		return {"name": "users/marathon_uid"}

	func update(document) -> Variant:
		if document is Node and not documents.has(document):
			documents.append(document)
		await Engine.get_main_loop().process_frame
		if str(document.doc_name).is_empty():
			return null
		updates += 1
		var plain := {}
		for key in document.keys():
			plain[key] = Utilities.from_firebase_type(document.document[key])
		stored = plain.duplicate(true)
		return {"name": "users/marathon_uid"}

	func write_calls() -> int:
		return updates + adds

	func free_documents() -> void:
		for d in documents:
			if is_instance_valid(d):
				d.free()
		documents.clear()


class FakeFs:
	extends RefCounted
	var col := FakeCollection.new()

	func collection(_path: String) -> FakeCollection:
		return col


class FakePlugin:
	extends Node
	var auth: Dictionary = {}


var fails: Array[String] = []
var stats := {
	"battles": 0, "waves": 0, "towers_built": 0, "upgrades": 0,
	"spells": 0, "shop_calls": 0, "wave_assists": 0, "samples": 0,
}
var _fs := FakeFs.new()
var _tiles: Array[Vector2i] = []
var _tile_idx := 0


func _init() -> void:
	_run.call_deferred()


func _node(name: String) -> Node:
	return root.get_node_or_null(name)


func _fail(msg: String) -> void:
	if fails.size() < 40:
		fails.append(msg)
	print("MARATHON_FAIL: ", msg)


func _sample(main: Node) -> void:
	stats["samples"] = int(stats["samples"]) + 1
	var dm: Node = _node("DataManager")
	if dm != null:
		if float(dm.get("data_money")) < 0.0:
			_fail("sample: data_money negative")
		if float(dm.get("data_diamond")) < 0.0:
			_fail("sample: data_diamond negative")
		if float(dm.get("data_token")) < 0.0:
			_fail("sample: data_token negative")
	var gs: Node = _node("GameSession")
	if gs != null and main != null and is_instance_valid(main):
		if float(gs.get("current_money_in_game_session")) < 0.0:
			_fail("sample: session money negative")
	var checked := 0
	for e in get_nodes_in_group("enemies"):
		var hp_v: Variant = e.get("hp")
		if hp_v != null and typeof(hp_v) == TYPE_FLOAT and is_nan(float(hp_v)):
			_fail("sample: enemy hp NaN")
			break
		checked += 1
		if checked >= 60:
			break
	if _fs.col.write_calls() != 0:
		_fail("sample: AUTOMATIC wrote to Firebase during gameplay (writes=%d)" % _fs.col.write_calls())


func _wait_sec(sec: float, main: Node = null) -> void:
	await create_timer(sec).timeout
	_sample(main)


func _wait_frames(n: int, main: Node = null) -> void:
	for _i in range(n):
		await process_frame
		_sample(main)


func _setup_player() -> void:
	var auth: Node = _node("AuthService")
	var ps: Node = _node("ProgressSync")
	var uid := "marathon_uid"
	if auth == null or ps == null:
		_fail("autoloads AuthService/ProgressSync missing")
		return
	auth.set("is_authenticated", true)
	auth.set("is_guest", false)
	auth.set("current_user", {"uid": uid, "is_registered": true})
	var plug := FakePlugin.new()
	plug.auth = {"idtoken": "fake_token_marathon", "localid": uid, "userid": uid}
	auth.set("_plugin_auth", plug)
	ps.set("_fs_collection_override", _fs)
	_fs.col.stored = {"uid": uid, "nickname": "Marathon"}
	var audio: Node = _node("AudioManager")
	if audio != null:
		audio.set("music_volume_db", -80.0)
		audio.set("sfx_volume_db", -80.0)


func _collect_tiles(main: Node) -> bool:
	_tiles.clear()
	_tile_idx = 0
	var map_node: Node = main.get("map_node")
	if map_node == null:
		return false
	var excl: Node = map_node.get_node_or_null("TowerExlusion")
	var ground: Node = map_node.get_node_or_null("Ground")
	if excl == null or ground == null:
		return false
	var path_root: Node = map_node.get_node_or_null("Path")
	if path_root != null:
		for child in path_root.get_children():
			if child is Path2D and (child as Path2D).curve != null:
				for point_v in (child as Path2D).curve.get_baked_points():
					var local_point: Vector2 = excl.to_local((child as Node2D).to_global(point_v))
					var center: Vector2i = excl.local_to_map(local_point)
					for d in [Vector2i(1, 0), Vector2i(-1, 0), Vector2i(0, 1), Vector2i(0, -1), Vector2i(1, 1), Vector2i(-1, -1), Vector2i(1, -1), Vector2i(-1, 1), Vector2i(2, 0), Vector2i(-2, 0), Vector2i(0, 2), Vector2i(0, -2)]:
						var cell: Vector2i = center + d
						if excl.get_cell_source_id(cell) == -1 and ground.get_cell_source_id(cell) != -1 and not _tiles.has(cell):
							_tiles.append(cell)
	if _tiles.size() < 6:
		var rect: Rect2i = ground.get_used_rect()
		for x in range(rect.position.x, rect.position.x + rect.size.x):
			for y in range(rect.position.y, rect.position.y + rect.size.y):
				var cell2 := Vector2i(x, y)
				if excl.get_cell_source_id(cell2) == -1 and ground.get_cell_source_id(cell2) != -1 and not _tiles.has(cell2):
					_tiles.append(cell2)
	return _tiles.size() >= 6

func _tile_occupied(main: Node, cell: Vector2i) -> bool:
	var map_node: Node = main.get("map_node")
	var excl: Node = map_node.get_node("TowerExlusion")
	for child in map_node.get_node("Turret").get_children():
		if child is Node2D and excl.map_to_local(cell).distance_to((child as Node2D).position) < 8.0:
			return true
	return false


func _tile_at_fraction(main: Node, frac: float) -> Vector2i:
	if _tiles.is_empty():
		return Vector2i(3, 7)
	var idx: int = clampi(int(float(_tiles.size()) * frac), 0, _tiles.size() - 1)
	for step in range(_tiles.size()):
		var cell: Vector2i = _tiles[(idx + step) % _tiles.size()]
		if not _tile_occupied(main, cell):
			return cell
	return _tiles[idx]


func _next_tile(main: Node) -> Vector2i:
	var map_node: Node = main.get("map_node")
	var excl: Node = map_node.get_node("TowerExlusion")
	# Пропускаем клетки, уже занятые нашими башнями (Turret-слой).
	while _tile_idx < _tiles.size():
		var cell: Vector2i = _tiles[_tile_idx]
		_tile_idx += 1
		var occupied := false
		for child in map_node.get_node("Turret").get_children():
			if child is Node2D and excl.map_to_local(cell).distance_to((child as Node2D).position) < 8.0:
				occupied = true
				break
		if not occupied:
			return cell
	return _tiles[_tiles.size() - 1] if not _tiles.is_empty() else Vector2i(3, 7)


func _try_build(main: Node, tower_type: String, tile: Vector2i, force_valid: bool = true) -> int:
	var bc: Node = main.get("build_controller")
	var map_node: Node = main.get("map_node")
	var layer: Node = map_node.get_node("Turret")
	var before: int = layer.get_child_count()
	bc.call("initiate_build_mode", tower_type, 1)
	await process_frame
	bc.set("build_tile", tile)
	bc.set("build_location", map_node.get_node("TowerExlusion").map_to_local(tile))
	bc.set("build_valid", force_valid)
	bc.call("verify_and_build")
	await process_frame
	await process_frame
	bc.call("cancel_build_mode")
	var delta: int = layer.get_child_count() - before
	if delta > 0:
		stats["towers_built"] = int(stats["towers_built"]) + delta
	return delta


func _upgrade_first_tower(main: Node, start_idx: int = 0) -> bool:
	var map_node: Node = main.get("map_node")
	var turrets: Array = map_node.get_node("Turret").get_children()
	for ti in range(turrets.size()):
		var turret: Node = turrets[(start_idx + ti) % maxi(1, turrets.size())]
		var stack: Array = [turret]
		while not stack.is_empty():
			var node: Node = stack.pop_back()
			if node.has_method("upgrade") and node != turret:
				node.call("upgrade")
				stats["upgrades"] = int(stats["upgrades"]) + 1
				return true
			for c in node.get_children():
				stack.append(c)
	return false


func _cast_spell(main: Node, spell_id: String) -> String:
	var sc: Node = main.get("spell_controller")
	if sc == null:
		return "no_controller"
	sc.call("add_core_energy", 999.0)
	var hud: Node = sc.get("hud")
	hud.set("equipped_spell_id", spell_id)
	sc.call("trigger_hotkey_toggle")
	for _i in range(12):
		await process_frame
		if bool(sc.get("is_aiming")):
			break
	if not bool(sc.get("is_aiming")):
		var blocked_v: Variant = hud.call("_is_battle_blocked") if hud.has_method("_is_battle_blocked") else "?"
		var pause_open_v: Variant = main.call("is_campaign_pause_menu_open") if main.has_method("is_campaign_pause_menu_open") else "?"
		var gec_v: Node = main.get("game_end_controller")
		var ended_v: Variant = gec_v.get("game_ended") if gec_v != null and "game_ended" in gec_v else "?"
		var can_cast_v: Variant = hud.call("can_cast_now") if hud.has_method("can_cast_now") else "?"
		return "not_aiming blocked=%s paused=%s pause_open=%s ended=%s cd=%.2f energy=%.1f can=%s" % [
			str(blocked_v), str(paused), str(pause_open_v), str(ended_v),
			float(hud.get("cooldown_left")), float(sc.get("core_energy")), str(can_cast_v)]
	var ground: Node = main.get("map_node").get_node("Ground")
	var target: Vector2 = ground.map_to_local(Vector2i(5, 7))
	hud.call("_commit_cast", target)
	for _i in range(8):
		await process_frame
	if float(hud.get("cooldown_left")) > 0.0:
		stats["spells"] = int(stats["spells"]) + 1
		return "ok"
	return "no_cooldown energy=%.0f" % float(sc.get("core_energy"))


func _wait_spawned(main: Node) -> bool:
	var deadline: int = Time.get_ticks_msec() + 40000
	var last_paused: bool = paused
	while Time.get_ticks_msec() < deadline:
		if paused != last_paused:
			print("MARATHON_PHASE paused flip -> %s (waiting spawn)" % str(paused))
			last_paused = paused
		if not get_nodes_in_group("enemies").is_empty():
			return true
		if not is_instance_valid(main):
			return false
		_sample(main)
		await create_timer(0.1).timeout
	return false


func _wait_wave_cleared(main: Node) -> bool:
	var spawned := false
	var deadline: int = Time.get_ticks_msec() + 100000
	var last_paused_w: bool = paused
	while Time.get_ticks_msec() < deadline:
		if paused != last_paused_w:
			print("MARATHON_PHASE paused flip -> %s (waiting clear)" % str(paused))
			last_paused_w = paused
		var enemies: Array[Node] = get_nodes_in_group("enemies")
		if not enemies.is_empty():
			if not spawned and enemies[0] is Node2D:
				print("MARATHON_PHASE first enemy at %s" % str((enemies[0] as Node2D).position))
			spawned = true
		elif spawned:
			var wc_v: Node = main.get("wave_controller")
			if wc_v == null or int(wc_v.get("active_spawn_sequences")) <= 0:
				return true
		_sample(main)
		await create_timer(0.25).timeout
		if Time.get_ticks_msec() > deadline:
			break
	# Таймаут: добиваем оставшихся прямым уроном (легитимная уборка хвоста).
	var survivors: Array = []
	for e in get_nodes_in_group("enemies"):
		if e is Node2D:
			survivors.append("%s@%s hp=%s" % [str(e.name), str((e as Node2D).position), str(e.get("hp"))])
	print("MARATHON_PHASE wave timeout survivors fps=%d: %s" % [Engine.get_frames_per_second(), str(survivors)])
	for e in get_nodes_in_group("enemies"):
		if e.get("hp") != null:
			e.set("hp", 0.0)
	stats["wave_assists"] = int(stats["wave_assists"]) + 1
	return spawned


func _start_battle(mode: int, level: int, money: float) -> Node:
	var gs: Node = _node("GameSession")
	gs.set("game_mode", mode)
	gs.set("current_level", level)
	gs.set("current_money_in_game_session", money)
	Engine.time_scale = 1.0
	if paused:
		paused = false
	change_scene_to_file("res://Scenes/UI/GameScene.tscn")
	var waited := 0.0
	while waited < 30.0:
		await create_timer(0.4).timeout
		paused = false
		var main: Node = _node("GameScene")
		if main != null and main.get("map_node") != null and main.get("build_controller") != null:
			stats["battles"] = int(stats["battles"]) + 1
			if not _collect_tiles(main):
				_fail("battle start: could not collect build tiles")
			return main
		waited += 0.4
	_fail("battle start: GameScene not ready in 30s")
	return null


func _end_battle_cleanup(main: Node) -> void:
	paused = false
	Engine.time_scale = 1.0
	if is_instance_valid(main):
		Engine.time_scale = 50.0
		await create_timer(0.5, true, false, true).timeout
		Engine.time_scale = 1.0
	if is_instance_valid(main):
		main.queue_free()
	await process_frame
	await process_frame
	await create_timer(1.0).timeout


func _run_battle_one() -> void:
	print("MARATHON_PHASE battle1 campaign win-path")
	var main: Node = await _start_battle(_GC.GameMode.CAMPAIGN, 1, 8000.0)
	if main == null:
		return
	var types := ["Turret_2", "Turret_5", "Turret_2", "Turret_5", "Turret_2", "Turret_5", "Turret_2", "Turret_5", "Turret_2", "Turret_5"]
	var gs0: Node = _node("GameSession")
	var fractions := [0.02, 0.05, 0.08, 0.11, 0.16, 0.24, 0.34, 0.48, 0.60, 0.72]
	for bi in range(types.size()):
		gs0.set("current_money_in_game_session", maxf(float(gs0.get("current_money_in_game_session")), 30000.0))
		if await _try_build(main, types[bi], _tile_at_fraction(main, fractions[bi])) <= 0:
			if await _try_build(main, types[bi], _next_tile(main)) <= 0:
				_fail("battle1: build failed for %s after retry" % types[bi])
	_sample(main)
	# Без принудительной валидности (как реальный _process от мыши) стройка
	# в headless не должна пройти: гейт build_valid работает сам.
	var gs: Node = _node("GameSession")
	var unforced: int = await _try_build(main, "Turret_2", _next_tile(main), false)
	if unforced > 0:
		_fail("battle1: tower built without forced validity (mouse-driven gate bypassed?)")
	# Нулевые средства: стройка запрещена, деньги не уходят в минус.
	gs.set("current_money_in_game_session", 0.0)
	var built_no_money: int = await _try_build(main, "Turret_2", _next_tile(main))
	if built_no_money > 0:
		_fail("battle1: tower built with zero money")
	if float(gs.get("current_money_in_game_session")) < 0.0:
		_fail("battle1: session money went negative")
	gs.set("current_money_in_game_session", 30000.0)
	for ui in range(6):
		_upgrade_first_tower(main, ui)
	var tower_positions: Array = []
	for tc in main.get("map_node").get_node("Turret").get_children():
		if tc is Node2D:
			tower_positions.append(str((tc as Node2D).position))
	print("MARATHON_PHASE battle1 towers at %s" % str(tower_positions))
	Engine.time_scale = 2.0
	var wave_ctrl: Node = main.get("wave_controller")
	var finished := false
	var total_waves: int = 0
	var wda: Variant = wave_ctrl.get("wave_data_all")
	if wda is Array:
		total_waves = (wda as Array).size()
	print("MARATHON_PHASE battle1 total_waves=%d local_wave=%s" % [total_waves, str(wave_ctrl.get("local_wave"))])
	if total_waves <= 0:
		_fail("battle1: wave_data_all empty (level data missing)")
		total_waves = 6
	var gs_b: Node = _node("GameSession")
	var money_battle_start: float = float(gs_b.get("current_money_in_game_session"))
	# Игра сама запускает следующую волну после спавна + WAVE_BREAK: вручную стартуем только первую.
	wave_ctrl.call("start_next_wave")
	stats["waves"] = int(stats["waves"]) + 1
	var gec: Node = main.get("game_end_controller")
	if gec == null:
		gec = main.get_node_or_null("GameEndController")
	var cast_wave_done: int = 0
	var spawned_seen := false
	var deadline: int = Time.get_ticks_msec() + 240000
	var ended_battle := false
	while Time.get_ticks_msec() < deadline:
		if not is_instance_valid(main):
			break
		_sample(main)
		var local_now: int = int(wave_ctrl.get("local_wave"))
		var enemies_now: Array = get_nodes_in_group("enemies")
		if not enemies_now.is_empty():
			spawned_seen = true
			stats["waves"] = maxi(int(stats["waves"]), local_now)
		if local_now >= 2 and local_now > cast_wave_done and not enemies_now.is_empty():
			cast_wave_done = local_now
			var cast_status: String = await _cast_spell(main, "spell_1")
			print("MARATHON_PHASE battle1 wave %d spell: %s" % [local_now, cast_status])
		if gec != null and "game_ended" in gec and bool(gec.get("game_ended")):
			ended_battle = true
			break
		if int(gs_b.get("base_health")) <= 0:
			break
		await create_timer(0.25).timeout
	var base_left: int = int(gs_b.get("base_health"))
	var money_left: float = float(gs_b.get("current_money_in_game_session"))
	print("MARATHON_PHASE battle1 end: ended=%s base=%d money_start=%.0f money_end=%.0f spawned=%s local=%d" % [
		str(ended_battle), base_left, money_battle_start, money_left, str(spawned_seen), int(wave_ctrl.get("local_wave")) if is_instance_valid(wave_ctrl) else -1])
	if base_left <= 0:
		_fail("battle1: base died during legit win attempt")
	elif not ended_battle:
		_fail("battle1: no auto-victory (ended=false after deadline)")
	if not spawned_seen:
		_fail("battle1: enemies never spawned")
	if int(stats["spells"]) < 1:
		_fail("battle1: no successful spell cast during battle")
	if money_left <= money_battle_start:
		_fail("battle1: no kill money earned (towers not firing?)")
	finished = ended_battle and base_left > 0
	Engine.time_scale = 1.0
	await _wait_sec(2.0, main)
	# Рестарт из результатов — официальный путь.
	var gec2: Node = main.get("game_end_controller") if is_instance_valid(main) else null
	if gec2 == null and is_instance_valid(main):
		gec2 = main.get_node_or_null("GameEndController")
	if gec2 != null and gec2.has_method("restart"):
		gec2.call("restart")
		await _wait_sec(2.0, null)
		print("MARATHON_PHASE battle1 restarted via GameEndController.restart")
	var battle1_scene: Node = _node("GameScene")
	if is_instance_valid(battle1_scene):
		await _end_battle_cleanup(battle1_scene)
	elif is_instance_valid(main):
		await _end_battle_cleanup(main)


func _run_battle_two() -> void:
	print("MARATHON_PHASE battle2 campaign defeat")
	var main: Node = await _start_battle(_GC.GameMode.CAMPAIGN, 2, 3000.0)
	if main == null:
		return
	for t in ["Turret_2", "Turret_5"]:
		await _try_build(main, t, _next_tile(main))
	Engine.time_scale = 4.0
	var wave_ctrl: Node = main.get("wave_controller")
	wave_ctrl.call("start_next_wave")
	stats["waves"] = int(stats["waves"]) + 1
	await _wait_sec(4.0, main)
	# Каст без энергии: не должен начинаться кулдаун и уходить в минус.
	var sc: Node = main.get("spell_controller")
	if sc != null:
		sc.set("core_energy", 0.0)
		var hud: Node = sc.get("hud")
		hud.set("equipped_spell_id", "spell_1")
		var cd_before: float = float(hud.get("cooldown_left"))
		sc.call("trigger_hotkey_toggle")
		await _wait_sec(0.4, main)
		if bool(sc.get("is_aiming")):
			var ground: Node = main.get("map_node").get_node("Ground")
			hud.call("_commit_cast", ground.map_to_local(Vector2i(5, 7)))
			await _wait_sec(0.3, main)
			if float(sc.get("core_energy")) < 0.0:
				_fail("battle2: energy went negative after zero-energy cast")
			if float(hud.get("cooldown_left")) > cd_before:
				_fail("battle2: zero-energy cast started cooldown")
	# Пауза посреди боя: игра заморожена, автоматика нет (PROCESS_MODE_ALWAYS).
	paused = true
	await _wait_sec(1.0, main)
	paused = false
	# Поражение настоящим путём.
	main.call("on_base_damage", 1000000)
	await _wait_sec(2.5, main)
	var gs: Node = _node("GameSession")
	if int(gs.get("base_health")) != 0:
		_fail("battle2: base_health not zero after fatal damage")
	await _end_battle_cleanup(main)


func _menu_chaos_phase() -> void:
	print("MARATHON_PHASE menu chaos (shop/skins/gifts/lang/save)")
	var dm: Node = _node("DataManager")
	# Ресурсы безопасными API (они же пишут сейв и дёргают автоматику).
	dm.call("add_data_money", 5000)
	dm.call("add_data_diamond", 300)
	dm.call("add_data_token", 50)
	await _wait_sec(0.6, null)
	# Магазин: валидная покупка, покупка без денег, битые id/слоты.
	var shop: Node = _node("ShopManager")
	if shop == null:
		_fail("menu chaos: ShopManager missing")
	else:
		var r1: Dictionary = shop.call("buy_chest", "chest_base")
		stats["shop_calls"] = int(stats["shop_calls"]) + 1
		_check_dict(r1, "buy_chest chest_base")
		var money_saved: int = int(dm.get("data_money"))
		var diamond_saved: int = int(dm.get("data_diamond"))
		var token_saved: int = int(dm.get("data_token"))
		var data_dict: Dictionary = dm.get("data")
		data_dict["Resources"]["money"] = 0
		data_dict["Resources"]["diamond"] = 0
		data_dict["Resources"]["token"] = 0
		dm.set("data_money", 0)
		dm.set("data_diamond", 0)
		dm.set("data_token", 0)
		var r2: Dictionary = shop.call("buy_chest", "chest_legendary")
		stats["shop_calls"] = int(stats["shop_calls"]) + 1
		_check_dict(r2, "buy_chest legendary without money")
		if bool(r2.get("ok", false)):
			_fail("menu chaos: legendary chest bought with zero funds (gold=0 diamonds=0)")
		var r3: Dictionary = shop.call("buy_daily_lot", 99)
		stats["shop_calls"] = int(stats["shop_calls"]) + 1
		_check_dict(r3, "buy_daily_lot slot 99")
		var r4: Dictionary = shop.call("buy_card_pack", "no_such_pack")
		stats["shop_calls"] = int(stats["shop_calls"]) + 1
		_check_dict(r4, "buy_card_pack invalid id")
		dm.call("add_data_money", money_saved)
		dm.call("add_data_diamond", diamond_saved)
		dm.call("add_data_token", token_saved)
	# Ежедневные подарки: дважды подряд.
	var gifts: Node = _node("DailyGiftsManager")
	if gifts != null and gifts.has_method("claim_today"):
		var g1: Dictionary = gifts.call("claim_today")
		_check_dict(g1, "daily gift first claim")
		var g2: Dictionary = gifts.call("claim_today")
		_check_dict(g2, "daily gift second claim")
	# Скин Eclipse (Turret_19T1/xp1) и Echoarchive (Turret_20T1/xp2) в сейв.
	var data_dict2: Dictionary = dm.get("data")
	if not (data_dict2.get("Skins") is Dictionary):
		data_dict2["Skins"] = {}
	var skins: Dictionary = data_dict2["Skins"]
	if not (skins.get("selected") is Dictionary):
		skins["selected"] = {}
	(skins["selected"] as Dictionary)["Turret_19T1"] = "xp1"
	(skins["selected"] as Dictionary)["Turret_20T1"] = "xp2"
	dm.set("data", data_dict2)
	dm.call("write_file")
	dm.call("load_game_data")
	await _wait_sec(0.4, null)
	var skins_after: Dictionary = dm.get("data").get("Skins", {})
	var selected_after: Dictionary = skins_after.get("selected", {}) if skins_after is Dictionary else {}
	if str(selected_after.get("Turret_19T1", "")) != "xp1":
		_fail("menu chaos: selected skin xp1 did not persist through reload (got '%s')" % str(selected_after.get("Turret_19T1", "?")))
	# Битый сейв: отрицательные и гигантские ресурсы → загрузка обязана зажать.
	var data_dict3: Dictionary = dm.get("data")
	data_dict3["Resources"]["money"] = -100
	data_dict3["Resources"]["diamond"] = 1000000000000
	dm.set("data", data_dict3)
	dm.call("write_file")
	dm.call("load_game_data")
	if float(dm.get("data_money")) < 0.0:
		_fail("menu chaos: negative money survived load")
	# Смена слота аккаунта туда-обратно.
	dm.call("reload_for_current_account")
	await _wait_sec(0.4, null)
	if float(dm.get("data_money")) < 0.0:
		_fail("menu chaos: negative money after account reload")
	# Язык туда-обратно.
	TranslationServer.set_locale("en")
	var en_text: String = tr("KEY_CLOUD_UPLOAD")
	TranslationServer.set_locale("ru")
	var ru_text: String = tr("KEY_CLOUD_UPLOAD")
	if en_text.is_empty() or ru_text.is_empty():
		_fail("menu chaos: cloud upload key empty in en/ru")
	print("MARATHON_PHASE menu chaos done (en='%s' ru='%s')" % [en_text.left(18), ru_text.left(18)])


func _check_dict(d: Dictionary, label: String) -> void:
	if not d.has("ok"):
		_fail("menu chaos: %s returned dict without ok: %s" % [label, str(d).left(80)])


func _run_battle_three() -> void:
	print("MARATHON_PHASE battle3 sandbox leave")
	var main: Node = await _start_battle(_GC.GameMode.SANDBOX, 1, 4000.0)
	if main == null:
		return
	for t in ["Turret_2", "Turret_5"]:
		await _try_build(main, t, _next_tile(main))
	Engine.time_scale = 3.0
	var wave_ctrl: Node = main.get("wave_controller")
	wave_ctrl.call("start_next_wave")
	stats["waves"] = int(stats["waves"]) + 1
	await _wait_sec(3.0, main)
	Engine.time_scale = 1.0
	if main.has_method("leave_battle_from_pause"):
		main.call("leave_battle_from_pause")
		print("MARATHON_PHASE battle3 left via leave_battle_from_pause")
	else:
		var gec: Node = main.get("game_end_controller")
		if gec == null:
			gec = main.get_node_or_null("GameEndController")
		if gec != null and gec.has_method("exit_menu"):
			gec.call("exit_menu")
			print("MARATHON_PHASE battle3 left via exit_menu")
		else:
			_fail("battle3: no leave path found")
	await _wait_sec(1.5, null)
	await _end_battle_cleanup(main)


func _run_battle_four() -> void:
	print("MARATHON_PHASE battle4 chaos spam x12")
	var main: Node = await _start_battle(_GC.GameMode.CAMPAIGN, 3, 6000.0)
	if main == null:
		return
	for t in ["Turret_2", "Turret_5", "Turret_2"]:
		await _try_build(main, t, _next_tile(main))
	Engine.time_scale = 12.0
	var wave_ctrl: Node = main.get("wave_controller")
	var dm: Node = _node("DataManager")
	var actions := ["build", "upgrade", "spell", "pause", "wave", "save", "build2"]
	var step := 0
	var spam_deadline: int = Time.get_ticks_msec() + 45000
	while Time.get_ticks_msec() < spam_deadline and is_instance_valid(main):
		var gs: Node = _node("GameSession")
		if int(gs.get("base_health")) <= 0:
			break
		var act: String = actions[step % actions.size()]
		step += 1
		match act:
			"build":
				await _try_build(main, "Turret_5", _next_tile(main))
			"build2":
				await _try_build(main, "Turret_2", _next_tile(main))
			"upgrade":
				_upgrade_first_tower(main)
			"spell":
				await _cast_spell(main, "spell_1")
			"pause":
				paused = true
				await create_timer(0.3).timeout
				paused = false
			"wave":
				wave_ctrl.call("start_next_wave")
				stats["waves"] = int(stats["waves"]) + 1
			"save":
				dm.call("write_file")
		_sample(main)
		await create_timer(0.8, true, false, true).timeout
	Engine.time_scale = 1.0
	if is_instance_valid(main):
		main.call("on_base_damage", 1000000)
		await _wait_sec(2.0, main)
	await _end_battle_cleanup(main)


func _run() -> void:
	await process_frame
	await process_frame
	_setup_player()
	await _wait_frames(10, null)
	await _run_battle_one()
	await _run_battle_two()
	await _menu_chaos_phase()
	await _run_battle_three()
	await _run_battle_four()
	# Финал: сейв на диске — валидный JSON с непустым Resources.
	var dm: Node = _node("DataManager")
	var save_text := ""
	var save_path: String = str(dm.call("save_path")) if dm.has_method("save_path") else ""
	if not save_path.is_empty() and FileAccess.file_exists(save_path):
		var f := FileAccess.open(save_path, FileAccess.READ)
		if f != null:
			save_text = f.get_as_text()
			f.close()
	var parsed: Variant = JSON.parse_string(save_text) if not save_text.is_empty() else null
	if not (parsed is Dictionary) or not (parsed as Dictionary).has("Resources"):
		_fail("final: save file missing/invalid at %s" % save_path)
	var ps: Node = _node("ProgressSync")
	var fs_writes: int = _fs.col.write_calls()
	if fs_writes != 0:
		_fail("final: AUTOMATIC wrote to Firebase %d times during marathon" % fs_writes)
	print("MARATHON_STATS battles=%d waves=%d towers=%d upgrades=%d spells=%d shop=%d assists=%d samples=%d fs_writes=%d ps_failures=%d ps_sent=%d" % [
		int(stats["battles"]), int(stats["waves"]), int(stats["towers_built"]),
		int(stats["upgrades"]), int(stats["spells"]), int(stats["shop_calls"]),
		int(stats["wave_assists"]), int(stats["samples"]), fs_writes,
		int(ps.get("cloud_push_failures")) if ps != null else -1,
		int(ps.pushes_sent) if ps != null else -1,
	])
	_fs.col.free_documents()
	paused = false
	Engine.time_scale = 1.0
	await create_timer(1.0).timeout
	if fails.is_empty():
		print("MARATHON OK")
		quit(0)
	else:
		for f in fails:
			print("MARATHON_FAIL_SUMMARY: ", f)
		quit(1)
