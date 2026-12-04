# Tests/PvpSpectatorSyncTests.gd
## Запуск: Tests/run_pvp_sync_tests.sh (headless) либо F6 на Tests/PvpSpectatorSyncTests.tscn.
##
## Проверяем зеркало PvP: значки скорости появляются и ИСЧЕЗАЮТ у соперника,
## дроны летают, значки босса №10 доезжают до чужой дороги и не воскресают
## после подбора.
extends Node

const SYNC := preload("res://Systems/PvPSpectatorSync.gd")
const ROAD_SPEED: PackedScene = preload("res://Scenes/SupportScenes/road_speed.tscn")

var _failures: int = 0
var _checks: int = 0

func _check(condition: bool, label: String) -> void:
	_checks += 1
	if condition:
		print("  ok: ", label)
	else:
		_failures += 1
		printerr("  FAIL: ", label)

func _map(map_name: String) -> Node2D:
	var map := Node2D.new()
	map.name = map_name
	add_child(map)
	return map

func _pad(map: Node, pos: Vector2, net_id: String = "") -> Node2D:
	var pad: Node2D = ROAD_SPEED.instantiate() as Node2D
	pad.position = pos
	if net_id != "":
		pad.set_meta("pvp_net_id", net_id)
	map.add_child(pad)
	return pad

func _ready() -> void:
	print("=== PvP spectator sync tests ===")
	await _test_collect_pads()
	await _test_mirror_pad_lifecycle()
	await _test_remote_pad_lands_on_own_map()
	await _test_boss_pad_on_opponent_road()
	await _test_boss_pad_consumed_by_opponent()
	await _test_drones()
	await _test_no_loop_with_spectator_copies()

	if _failures == 0:
		print("PVP_SYNC_TESTS PASS checks=%d failures=0" % _checks)
	else:
		printerr("PVP_SYNC_TESTS FAIL checks=%d failures=%d" % [_checks, _failures])
	get_tree().quit(0 if _failures == 0 else 1)

func _test_collect_pads() -> void:
	print("- collect: значки своей карты")
	var own := _map("OwnMapA")
	var mirror := _map("MirrorMapA")
	var pad := _pad(own, Vector2(120, 40))
	var effects: Array = SYNC.collect(own, mirror)
	_check(effects.size() == 1, "один значок → один эффект (got %d)" % effects.size())
	if effects.size() == 1:
		var eff: Dictionary = effects[0]
		_check(str(eff.get("type")) == "speed", "тип speed")
		_check(not bool(eff.get("remote", true)), "значок своей карты не remote")
		var pos: Array = eff.get("pos", [])
		_check(pos.size() == 2 and absf(float(pos[0]) - 120.0) <= 1.0, "позиция в координатах карты")
		_check(str(eff.get("id", "")).begins_with("sp_"), "у значка без net_id есть стабильный id")
	pad.queue_free()
	await get_tree().process_frame
	own.queue_free()
	mirror.queue_free()
	await get_tree().process_frame

func _test_mirror_pad_lifecycle() -> void:
	print("- mirror: значок соперника появляется и исчезает")
	var mirror := _map("MirrorMapB")
	var own := _map("OwnMapB")
	var registry := {"spectator": {}, "own": {}, "consumed": {}}
	SYNC.apply(mirror, own, [{"id": "sp_1", "type": "speed", "pos": [50, 60]}], registry)
	_check(registry["spectator"].has("sp_1"), "значок соперника создан")
	var node: Node = registry["spectator"].get("sp_1")
	_check(node != null and is_instance_valid(node), "узел жив")
	_check(node.has_meta("pvp_spectator"), "помечен как декорация")
	_check(not node.has_meta("pvp_net_id"), "у декорации нет net_id (иначе улетит обратно)")
	if node is Node2D:
		_check((node as Node2D).position.is_equal_approx(Vector2(50, 60)), "позиция совпадает")

	# Позиция обновилась — тот же узел, без дублей.
	SYNC.apply(mirror, own, [{"id": "sp_1", "type": "speed", "pos": [70, 80]}], registry)
	_check(registry["spectator"].size() == 1, "дубль не создан")
	if node is Node2D:
		_check((node as Node2D).position.is_equal_approx(Vector2(70, 80)), "позиция обновлена")

	# Соперник подобрал значок — у нас он обязан исчезнуть.
	SYNC.apply(mirror, own, [], registry)
	_check(registry["spectator"].is_empty(), "реестр очищен после исчезновения")
	await get_tree().process_frame
	_check(not is_instance_valid(node) or node.is_queued_for_deletion(), "узел удалён")

	mirror.queue_free()
	own.queue_free()
	await get_tree().process_frame

func _test_remote_pad_lands_on_own_map() -> void:
	print("- remote: значок босса соперника появляется на моей дороге")
	var own := _map("OwnMapC")
	var mirror := _map("MirrorMapC")
	var registry := {"spectator": {}, "own": {}, "consumed": {}}
	var eff := {"id": "boss10_1_0", "type": "speed", "pos": [10, 20], "remote": true}
	SYNC.apply(mirror, own, [eff], registry)
	_check(registry["own"].has("boss10_1_0"), "значок поставлен на мою карту")
	var pad: Node = registry["own"].get("boss10_1_0")
	_check(pad != null and is_instance_valid(pad), "узел жив")
	_check(not pad.has_meta("pvp_spectator"), "это настоящий значок (не декорация)")
	_check(pad.is_in_group("speed"), "в группе speed → враги его подберут")
	if "lifetime" in pad:
		_check(float(pad.lifetime) > 0.0, "ограниченное время жизни")
	_check(registry["spectator"].is_empty(), "на зеркале дубля нет")

	# Враг подобрал значок → очередь удаления → больше не создаём.
	pad.queue_free()
	await get_tree().process_frame
	SYNC.apply(mirror, own, [eff], registry)
	_check(registry["own"].is_empty(), "реестр своих значков очищен")
	_check(registry["consumed"].has("boss10_1_0"), "id запомнен как подобранный")
	_check(own.get_child_count() == 0, "значок не воскрес")
	SYNC.apply(mirror, own, [eff], registry)
	_check(own.get_child_count() == 0, "и на следующем пакете тоже")

	own.queue_free()
	mirror.queue_free()
	await get_tree().process_frame

func _test_boss_pad_on_opponent_road() -> void:
	print("- boss: значок, оставленный моим боссом на чужой дороге, уходит в сеть")
	var own := _map("OwnMapD")
	var mirror := _map("MirrorMapD")
	var boss_pad := _pad(mirror, Vector2(33, 44), "boss10_9_2")
	_check(float(boss_pad.get("lifetime")) >= 0.0, "lifetime есть у road_speed")
	var effects: Array = SYNC.collect(own, mirror)
	_check(effects.size() == 1, "ровно один эффект (got %d)" % effects.size())
	if effects.size() == 1:
		_check(bool(effects[0].get("remote", false)), "помечен remote")
		_check(str(effects[0].get("id")) == "boss10_9_2", "id сохранён")
	boss_pad.queue_free()
	await get_tree().process_frame
	own.queue_free()
	mirror.queue_free()
	await get_tree().process_frame

func _test_drones() -> void:
	print("- drones: дрон соперника виден и летит")
	var mirror := _map("MirrorMapE")
	var own := _map("OwnMapE")
	var registry := {"spectator": {}, "own": {}, "consumed": {}}
	SYNC.apply(mirror, own, [{"id": "dr_1", "type": "drone", "pos": [0, 0], "returning": false}], registry)
	_check(registry["spectator"].has("dr_1"), "дрон создан на карте соперника")
	var drone: Node = registry["spectator"].get("dr_1")
	_check(drone != null and is_instance_valid(drone), "узел дрона жив")
	_check(bool(drone.get("is_spectator_drone")), "дрон в режиме наблюдателя")
	_check(not drone.is_in_group("drones"), "призрак не попадает в группу настоящих дронов")
	await get_tree().process_frame
	_check(is_instance_valid(drone) and drone.is_inside_tree(), "дрон не удалился сам (нет home_tower)")

	SYNC.apply(mirror, own, [{"id": "dr_1", "type": "drone", "pos": [200, 100], "returning": true}], registry)
	_check(registry["spectator"].size() == 1, "дрон не дублируется")
	_check(bool(drone.get("is_returning")), "статус возврата пришёл")
	await get_tree().process_frame
	await get_tree().process_frame
	if drone is Node2D:
		_check((drone as Node2D).position.x > 20.0, "дрон сдвинулся к присланной позиции")

	SYNC.apply(mirror, own, [], registry)
	await get_tree().process_frame
	_check(registry["spectator"].is_empty(), "дрон убран, когда пропал у соперника")

	mirror.queue_free()
	own.queue_free()
	await get_tree().process_frame

func _test_no_loop_with_spectator_copies() -> void:
	print("- loop: декорации не отправляются обратно")
	var own := _map("OwnMapF")
	var mirror := _map("MirrorMapF")
	var registry := {"spectator": {}, "own": {}, "consumed": {}}
	SYNC.apply(mirror, own, [{"id": "sp_loop", "type": "speed", "pos": [5, 5]}], registry)
	var effects: Array = SYNC.collect(mirror, own)
	_check(effects.is_empty(), "декорации на зеркале не собираются (got %d)" % effects.size())
	mirror.queue_free()
	own.queue_free()
	await get_tree().process_frame


## Соперник подобрал значок моего босса → значок должен исчезнуть с моего
## зеркала сразу, а не висеть до конца боя («дорога забросана значками»).
func _test_boss_pad_consumed_by_opponent() -> void:
	print("- boss: подобранный соперником значок убирается с зеркала")
	var own := _map("OwnMapG")
	var mirror := _map("MirrorMapG")
	var boss_pad := _pad(mirror, Vector2(50, 60), "boss10_7_1")
	SYNC.register_boss_pad(boss_pad, mirror)
	var registry := {"spectator": {}, "own": {}, "consumed": {}}
	var echo_packet: Array = [{"id": "boss10_7_1", "type": "speed", "pos": [50, 60], "remote": false}]
	SYNC.apply(mirror, own, echo_packet, registry)
	_check(mirror.get_child_count() == 1, "пока соперник не подобрал — значок на месте (got %d)" % mirror.get_child_count())
	_check(not boss_pad.is_queued_for_deletion(), "значок не удаляется от простого повтора пакета")
	# Соперник подобрал значок: в его пакете эффектов больше нет.
	SYNC.apply(mirror, own, [], registry)
	await get_tree().process_frame
	_check(not is_instance_valid(boss_pad) or boss_pad.is_queued_for_deletion(),
		"подобранный значок убран с зеркала (не висит до конца боя)")
	SYNC._boss_pads.erase(str(mirror.get_instance_id()))
	SYNC._boss_confirmed.erase(str(mirror.get_instance_id()))
	mirror.queue_free()
	own.queue_free()
	await get_tree().process_frame
