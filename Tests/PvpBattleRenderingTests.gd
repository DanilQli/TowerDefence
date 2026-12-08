# Tests/PvpBattleRenderingTests.gd
## Видны ли на экране боя то, что присылает соперник: башни, враги и эффекты
## (дроны, значки скорости, пьедесталы кристаллов).
##
## Тест поднимает настоящую PvP-сцену (Scenes/UI/pvp_game_scene.tscn), берёт из
## неё реальный контейнер соперника и скармливает ему пакет opponent_state —
## ровно в том виде, в каком он приходит с сервера (после JSON).
## Так проверяется не «модуль сам с собой», а то, что игрок реально увидит.
extends Node

const PVP_SCENE := "res://Scenes/UI/pvp_game_scene.tscn"

var errors: int = 0


func check(ok: bool, label: String) -> void:
	if ok:
		print("PASS: ", label)
	else:
		errors += 1
		printerr("FAIL: ", label)


## Пакет так, как его вернёт network: числа после JSON приходят float,
## лишние поля исчезают, вложенные массивы становятся Array.
func _through_json(packet: Dictionary) -> Dictionary:
	var encoded := JSON.stringify(packet)
	var parsed: Variant = JSON.parse_string(encoded)
	return parsed if parsed is Dictionary else {}


func _find_child_with_script(parent: Node, script_path: String) -> Node:
	for child in parent.get_children():
		var script: Script = child.get_script()
		if script != null and str(script.resource_path) == script_path:
			return child
	return null


func _count_spectator(parent: Node) -> int:
	var total := 0
	for child in parent.get_children():
		if child.has_meta("pvp_spectator"):
			total += 1
	return total


func _ready() -> void:
	await get_tree().process_frame
	var packed := load(PVP_SCENE) as PackedScene
	check(packed != null, "PvP-сцена загружается")
	var scene := packed.instantiate()
	add_child(scene)
	await get_tree().process_frame
	await get_tree().process_frame

	var opponent = scene.get_node_or_null("CanvasLayer/HBoxContainer/Player2Container")
	check(opponent != null, "контейнер соперника найден")
	if opponent == null:
		print("PVP_BATTLE_RENDER_TESTS FAIL")
		get_tree().quit(1)
		return
	var mirror_map: Node = opponent.map_node
	check(mirror_map != null and mirror_map.is_inside_tree(), "карта соперника на экране")

	# --- 1. Полный пакет: башни, враги и все виды эффектов ------------------
	var packet := {
		"type": "opponent_state",
		"hp": 82,
		"money": 340.0,
		"wave": 5,
		"towers": [
			{"type": "Turret_1T1", "pos": [200.0, 300.0], "lvl": 2, "synth_tier": 0},
			{"type": "Turret_4T1", "pos": [260.0, 360.0], "lvl": 1, "synth_tier": 0},
		],
		"enemies": [
			{"net_id": "e1", "name": "Enemy_1", "hp": 40.0, "max_hp": 60.0, "progress": 0.3, "variant": 0},
			{"net_id": "e2", "name": "Enemy_3", "hp": 70.0, "max_hp": 70.0, "progress": 0.62, "variant": 0},
		],
		"effects": [
			{"id": "dr_1", "type": "drone", "pos": [260.0, 380.0], "returning": false, "strategy": 0},
			{"id": "sp_1", "type": "speed", "pos": [120.0, 140.0]},
			{"id": "pedestal_3_4", "type": "crystal_pedestal", "pos": [3, 4]},
		],
	}
	opponent.sync_opponent_state(_through_json(packet))
	await get_tree().process_frame

	# --- 2. Башни соперника видны ------------------------------------------
	check(opponent.spectator_towers_map.size() == 2, "две башни соперника на экране: %d" % opponent.spectator_towers_map.size())
	var turret_layer: Node = mirror_map.find_child("Turret", true, false)
	var visible_towers := 0
	if turret_layer != null:
		for child in turret_layer.get_children():
			if child.has_method("has_method") and child.get("type") != null:
				visible_towers += 1
	check(visible_towers >= 2, "башни лежат в слое Turret карты соперника: %d" % visible_towers)
	var first_tower: Node = null
	for pos in opponent.spectator_towers_map.keys():
		first_tower = opponent.spectator_towers_map[pos]
		break
	check(first_tower != null and bool(first_tower.get("is_opponent")), "башня помечена как чужая (нельзя строить/чинить)")

	# --- 3. Враги соперника видны ------------------------------------------
	check(opponent.spectator_enemies.size() == 2, "два врага соперника на экране: %d" % opponent.spectator_enemies.size())
	var path_node: Node = mirror_map.find_child("Path", true, false)
	var enemy_nodes := 0
	if path_node != null:
		for path in path_node.get_children():
			for enemy in path.get_children():
				if enemy.has_meta("network_id") or enemy.get("is_spectator_enemy"):
					enemy_nodes += 1
	check(enemy_nodes >= 2, "враги добавлены на путь карты соперника: %d" % enemy_nodes)
	var spec_enemy: Node = opponent.spectator_enemies.values()[0]
	check(bool(spec_enemy.get("is_spectator_enemy")), "враг помечен как чужой (не даёт денег за убийство)")

	# --- 4. Эффекты: дрон, значок скорости, пьедестал ----------------------
	var drone: Node = _find_child_with_script(mirror_map, "res://Scenes/Turrets/Drone.gd")
	check(drone != null, "дрон соперника виден на его поле")
	check(drone != null and drone.has_meta("pvp_spectator"), "дрон помечен как чужой (не улетает обратно в сеть)")
	check(drone != null and bool(drone.get("is_spectator_drone")), "дрон работает в режиме наблюдателя")
	var pad: Node = _find_child_with_script(mirror_map, "res://Scenes/SupportScenes/road_speed.gd")
	check(pad != null, "значок скорости соперника виден")
	var pedestal: Node = mirror_map.get_node_or_null("CrystalPedestal_3_4")
	check(pedestal != null, "пьедестал кристалла соперника виден")
	check(mirror_map.get_children().size() > 0 and _count_spectator(mirror_map) >= 2,
		"на зеркальной карте есть чужие декорации: %d" % _count_spectator(mirror_map))

	# Дрон не попадает в общую группу «drones» — иначе он бы ушёл назад в сеть
	# как собственный и зациклил обмен.
	var own_drones := get_tree().get_nodes_in_group("drones")
	check(own_drones.is_empty(), "чужой дрон не попал в группу своих дронов")

	# --- 5. Обновление и исчезновение -------------------------------------
	packet["effects"] = [
		{"id": "sp_1", "type": "speed", "pos": [120.0, 140.0]},
		{"id": "pedestal_3_4", "type": "crystal_pedestal", "pos": [3, 4]},
	]
	packet["enemies"] = [
		{"net_id": "e1", "name": "Enemy_1", "hp": 40.0, "max_hp": 60.0, "progress": 0.35, "variant": 0},
	]
	packet["wave"] = 6
	opponent.sync_opponent_state(_through_json(packet))
	await get_tree().process_frame
	await get_tree().process_frame
	var drone_after: Node = _find_child_with_script(mirror_map, "res://Scenes/Turrets/Drone.gd")
	check(drone_after == null, "дрон исчез, когда соперник его убрал")
	check(opponent.spectator_enemies.size() == 1, "исчезнувший враг убран с экрана: %d" % opponent.spectator_enemies.size())
	check(_find_child_with_script(mirror_map, "res://Scenes/SupportScenes/road_speed.gd") != null,
		"значок скорости остался, он ещё в пакете")

	# --- 6. Пришедший дрон появляется снова -------------------------------
	packet["effects"] = [
		{"id": "dr_2", "type": "drone", "pos": [300.0, 420.0], "returning": true, "strategy": 1},
	]
	opponent.sync_opponent_state(_through_json(packet))
	await get_tree().process_frame
	var drone2: Node = _find_child_with_script(mirror_map, "res://Scenes/Turrets/Drone.gd")
	check(drone2 != null, "новый дрон соперника появился")
	check(drone2 != null and absf(drone2.position.x - 300.0) < 60.0, "дрон появился рядом с позицией из пакета")

	# --- 7. Отправляющая сторона: реальный клиент собирает свои эффекты ------
	var my_container = scene.get_node_or_null("CanvasLayer/HBoxContainer/Player1Container")
	check(my_container != null, "контейнер игрока найден")
	if my_container != null:
		var my_map: Node = my_container.map_node
		# Настоящий дрон: в полёте он требует домашнюю башню и без неё
		# удаляется, поэтому держим его в режиме наблюдателя, но кладём в группу
		# «drones» руками — коллектор ищет эффекты именно по группе.
		var my_drone := (load("res://Scenes/Turrets/Drone.tscn") as PackedScene).instantiate() as Node2D
		my_drone.name = "TestDrone"
		my_drone.set("is_spectator_drone", true)
		my_drone.add_to_group("drones")
		my_drone.position = Vector2(310.0, 470.0)
		my_map.add_child(my_drone)
		await get_tree().process_frame
		var outgoing: Array = my_container.call("get_local_effects")
		var has_drone := false
		for eff in outgoing:
			if eff is Dictionary and str(eff.get("type", "")) == "drone":
				has_drone = true
		check(has_drone, "мой дрон попадает в пакет для соперника")
		var towers_out: Array = my_container.call("get_local_towers")
		check(towers_out is Array, "башни для пакета собираются")
		var enemies_out: Array = my_container.call("get_local_enemies")
		check(enemies_out is Array, "враги для пакета собираются")
		my_drone.queue_free()

	scene.queue_free()
	await get_tree().process_frame
	print("PVP_BATTLE_RENDER_TESTS ", "PASS" if errors == 0 else "FAIL")
	get_tree().quit(0 if errors == 0 else 1)
