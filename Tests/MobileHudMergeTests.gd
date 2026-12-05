# Tests/MobileHudMergeTests.gd
## Запуск: Tests/run_hud_merge_tests.sh (headless) либо F6 на Tests/MobileHudMergeTests.tscn.
##
## Проверяем общую верхнюю полосу мобильного PvP: мои HP/деньги/волна слева,
## соперника справа, центральная полоса скрыта, разделитель 2 px, а скрипты
## контейнеров продолжают находить свои узлы через external_hud.
extends Node

const PVP_SCENE: PackedScene = preload("res://Scenes/Mobile/pvp_game_scene_mobile.tscn")
const AI_SCENE: PackedScene = preload("res://Scenes/Mobile/pvp_ai_scene_mobile.tscn")

var _failures: int = 0
var _checks: int = 0

func _check(condition: bool, label: String) -> void:
	_checks += 1
	if condition:
		print("  ok: ", label)
	else:
		_failures += 1
		printerr("  FAIL: ", label)

func _ready() -> void:
	print("=== Mobile HUD merge tests ===")
	_test_pvp_scene()
	_test_ai_scene()
	await _test_idempotent()
	await _test_dividers_and_heights()
	await _test_scene_smoke()
	_test_banner_metrics()
	await _test_desktop_two_bars()

	if _failures == 0:
		print("HUD_MERGE_TESTS PASS checks=%d failures=0" % _checks)
	else:
		printerr("HUD_MERGE_TESTS FAIL checks=%d failures=%d" % [_checks, _failures])
	get_tree().quit(0 if _failures == 0 else 1)

func _containers(scene: Node) -> Array:
	var p1 := scene.get_node_or_null("CanvasLayer/HBoxContainer/Player1Container")
	var p2 := scene.get_node_or_null("CanvasLayer/HBoxContainer/Player2Container")
	return [p1, p2]

func _test_pvp_scene() -> void:
	print("- PvP: полосы соединены")
	var scene: Node = PVP_SCENE.instantiate()
	var pair := _containers(scene)
	var p1: Control = pair[0]
	var p2: Control = pair[1]
	_check(p1 != null and p2 != null, "контейнеры на месте")
	var bar := MobileHudMerge.merge(p1, p2)
	_check(bar != null, "слияние выполнено")
	var my_bar := p1.get_node_or_null("UI/HUD/InfoBar") as Control
	_check(my_bar != null and not my_bar.visible, "центральная полоса игрока скрыта")
	_check(my_bar != null and my_bar.offset_bottom <= 0.5, "и не занимает высоту")
	_check(bar != null and bar.has_node("MergedRow/MyCol/H2/HP"), "мои HP в верхней полосе")
	_check(bar != null and bar.has_node("MergedRow/MyCol/H/Money"), "мои деньги в верхней полосе")
	_check(bar != null and bar.has_node("MergedRow/MyCol/H3/WaveValue"), "моя волна в верхней полосе")
	_check(bar != null and bar.has_node("MergedRow/OppCol/H2/HP"), "HP соперника в верхней полосе")
	_check(bar != null and bar.has_node("MergedRow/OppCol/H2/BtnExitPvP"), "кнопка выхода переехала вместе с полосой")
	_check(bar != null and bar.has_node("MergedRow/OppCol/OpponentTag"), "метка соперника на месте")
	_check(bar != null and bar.has_node("MergedRow/MyCol/Caption"), "подпись «ВЫ» есть")
	_check(p1.get("external_hud") != null, "игрок получает external_hud")
	_check(p2.get("external_hud") != null, "соперник получает external_hud")
	var hud_from_player: Node = p1.call("_hud", "H2/HP")
	_check(hud_from_player != null and hud_from_player == bar.get_node_or_null("MergedRow/MyCol/H2/HP"),
		"_hud() игрока находит HP в общей полосе")
	var hud_from_opp: Node = p2.call("_hud", "H2/HP")
	_check(hud_from_opp != null and hud_from_opp == bar.get_node_or_null("MergedRow/OppCol/H2/HP"),
		"_hud() соперника находит свои HP")
	# Ничего не потерялось: в полосе игрока не осталось цифр.
	_check(my_bar != null and not my_bar.has_node("H2") and not my_bar.has_node("H"), "в старой полосе не осталось дублей")
	scene.free()

func _test_ai_scene() -> void:
	print("- PvP с ИИ: та же схема")
	var scene: Node = AI_SCENE.instantiate()
	var pair := _containers(scene)
	var p1: Control = pair[0]
	var p2: Control = pair[1]
	var bar := MobileHudMerge.merge(p1, p2)
	_check(bar != null, "слияние выполнено")
	_check(bar != null and bar.has_node("MergedRow/OppCol/H2/BtnSpeedAI"), "кнопка ускорения на месте")
	_check(bar != null and bar.has_node("MergedRow/MyCol/H3/WaveValue"), "моя волна на месте")
	scene.free()

func _test_idempotent() -> void:
	print("- повторный вызов ничего не дублирует")
	var scene: Node = PVP_SCENE.instantiate()
	var pair := _containers(scene)
	var p1: Control = pair[0]
	var p2: Control = pair[1]
	var bar := MobileHudMerge.merge(p1, p2)
	var again := MobileHudMerge.merge(p1, p2)
	_check(again == null, "второй вызов пропускается")
	_check(bar.get_node_or_null("MergedRow") != null, "строка одна")
	_check(bar.get_node("MergedRow").get_child_count() == 3, "в строке ровно 3 блока (моя половина, разделитель, половина соперника)")
	scene.free()
	await get_tree().process_frame

func _test_dividers_and_heights() -> void:
	print("- разделитель 2 px и место под карту")
	var scene: Node = PVP_SCENE.instantiate()
	var pair := _containers(scene)
	var p1: Control = pair[0]
	var p2: Control = pair[1]
	var stack := p1.get_parent() as Control
	var before_top: float = stack.offset_top
	var before_center: float = (p1.get_node("UI/HUD/InfoBar") as Control).custom_minimum_size.y
	var bar := MobileHudMerge.merge(p1, p2)
	var divider := stack.get_node_or_null("DividerBar") as Control
	_check(divider != null, "разделитель найден")
	_check(divider != null and is_equal_approx(divider.custom_minimum_size.y, 2.0), "разделитель = 2 px")
	_check(stack.offset_top <= 24.5, "верхний отступ уменьшен (%.0f → %.0f)" % [before_top, stack.offset_top])
	_check((p1.get_node("UI/HUD/InfoBar") as Control).custom_minimum_size.y == 0.0,
		"центральная полоса больше не занимает %.0f px" % before_center)
	_check(bar.custom_minimum_size.y >= 64.0, "верхняя полоса достаточно высокая")
	var gained: float = (before_top - stack.offset_top) + before_center
	_check(gained >= 100.0, "карте вернулось больше 100 px (%.0f px)" % gained)
	scene.free()
	await get_tree().process_frame

func _test_scene_smoke() -> void:
	print("- сцена PvP с ИИ запускается целиком")
	var node: Node = AI_SCENE.instantiate()
	add_child(node)
	await get_tree().process_frame
	await get_tree().process_frame
	await get_tree().process_frame
	var p1 := node.get_node_or_null("CanvasLayer/HBoxContainer/Player1Container")
	var p2 := node.get_node_or_null("CanvasLayer/HBoxContainer/Player2Container")
	_check(p1 != null and p2 != null, "контейнеры поднялись")
	if p1 != null and p2 != null:
		var bar := p2.get_node_or_null("UI/HUD/InfoBar")
		_check(bar != null and bar.has_node("MergedRow/MyCol/H2/HP"), "после _ready полосы соединены")
		_check(not (p1.get_node("UI/HUD/InfoBar") as Control).visible, "центральная полоса скрыта уже на старте")
	node.queue_free()
	await get_tree().process_frame

func _test_banner_metrics() -> void:
	print("- плашка «соперник отключился» на телефоне ниже и крупнее")
	var probe: Node = preload("res://Systems/PvPConnectionStatus.gd").new()
	var mobile: Dictionary = probe.banner_metrics(true)
	var desktop: Dictionary = probe.banner_metrics(false)
	_check(float(mobile.top) > float(desktop.top), "на телефоне плашка ниже (%.0f > %.0f)" % [float(mobile.top), float(desktop.top)])
	_check(int(mobile.font_size) > int(desktop.font_size), "шрифт крупнее (%d > %d)" % [int(mobile.font_size), int(desktop.font_size)])
	_check(float(mobile.top) >= 96.0, "плашка не накрывает общую верхнюю полосу")
	_check(float(mobile.height) >= 90.0, "плашка выше, текст не срезается")
	probe.free()

## ПК: общая полоса — мобильное решение. На ПК должны остаться ДВЕ отдельные
## полосы (своя и соперника), как было до правок.
func _test_desktop_two_bars() -> void:
	print("- ПК: две отдельные полосы, без общего HUD")
	for path in ["res://Scenes/UI/pvp_game_scene.tscn", "res://Scenes/UI/pvp_ai_scene.tscn"]:
		var scene: Node = (load(path) as PackedScene).instantiate()
		add_child(scene)
		for i in range(4):
			await get_tree().process_frame
		var p1 := scene.get_node_or_null("CanvasLayer/HBoxContainer/Player1Container") as Control
		var p2 := scene.get_node_or_null("CanvasLayer/HBoxContainer/Player2Container") as Control
		_check(p1 != null and p2 != null, "ПК-контейнеры поднялись (%s)" % path.get_file())
		if p1 == null or p2 == null:
			scene.queue_free()
			continue
		_check(scene.find_child("MergedInfoBar", true, false) == null,
			"общая полоса не создаётся (%s)" % path.get_file())
		var divider := p1.get_node_or_null("ColorRect") as ColorRect
		_check(divider != null and absf(divider.size.x - 6.0) <= 0.5 and divider.color == Color(0, 0, 0, 1),
			"между полями чёрная полоса 6 px (%s)" % ((divider.size.x) if divider else "нет"))
		_check(p2.get_node_or_null("ColorRect") == null,
			"лишней вертикальной черты справа нет (%s)" % path.get_file())
		_check(p1.clip_contents and p2.clip_contents,
			"контейнеры полей обрезают карту по краям (%s)" % path.get_file())
		var map1 := p1.get_node_or_null("Map") as Node2D
		_check(map1 != null and map1.scale.x * 768.0 >= p1.size.x - 1.0,
			"карта заполняет всю ширину половины без чёрного зазора (%s)" % path.get_file())
		var my_bar := p1.get_node_or_null("UI/HUD/InfoBar") as Control
		var opp_bar := p2.get_node_or_null("UI/HUD/InfoBar") as Control
		_check(my_bar != null and my_bar.visible, "своя полоса видна (%s)" % path.get_file())
		_check(opp_bar != null and opp_bar.visible, "полоса соперника видна (%s)" % path.get_file())
		var hp_node: Node = p1.call("_hud", "H2/HP")
		_check(hp_node != null and my_bar != null and my_bar.is_ancestor_of(hp_node),
			"HP читается из своей полосы (%s)" % path.get_file())
		GameSession.start_base_health(100)
		p1.call("on_base_damage", 13)
		var hp_label := hp_node as Label
		_check(hp_label != null and hp_label.text == "87",
			"HP без «слеша», только текущее значение (%s)" % (hp_label.text if hp_label else "—"))
		scene.queue_free()
		await get_tree().process_frame

func _test_desktop_merge() -> void:
	print("- ПК: одна общая полоса на всю ширину")
	var scene: Node = (load("res://Scenes/UI/pvp_game_scene.tscn") as PackedScene).instantiate()
	add_child(scene)
	for i in range(4):
		await get_tree().process_frame
	var p1 := scene.get_node_or_null("CanvasLayer/HBoxContainer/Player1Container") as Control
	var p2 := scene.get_node_or_null("CanvasLayer/HBoxContainer/Player2Container") as Control
	_check(p1 != null and p2 != null, "ПК-контейнеры поднялись")
	if p1 == null or p2 == null:
		scene.queue_free()
		return
	var bar := scene.get_node_or_null("CanvasLayer/MergedInfoBar") as Control
	if bar == null:
		bar = scene.find_child("MergedInfoBar", true, false) as Control
		if bar != null:
			print("    (полоса лежит в ", bar.get_path(), ")")
	_check(bar != null, "создана общая полоса на всю ширину")
	if bar != null:
		_check(bar.has_node("MergedRow/MyCol/H2/HP"), "мои HP в общей полосе (ПК)")
		_check(bar.has_node("MergedRow/MyCol/H/Money"), "мои деньги в общей полосе (ПК)")
		_check(bar.has_node("MergedRow/MyCol/H3/WaveValue"), "моя волна в общей полосе (ПК)")
		_check(bar.has_node("MergedRow/OppCol/H2/HP"), "HP соперника в общей полосе (ПК)")
		_check(bar.anchor_right >= 0.99, "полоса растянута на всю ширину экрана")
	var my_bar := p1.get_node_or_null("UI/HUD/InfoBar") as Control
	_check(my_bar != null and not my_bar.visible, "чёрная полоса игрока по центру скрыта (ПК)")
	var opp_bar := p2.get_node_or_null("UI/HUD/InfoBar") as Control
	_check(opp_bar != null and not opp_bar.visible, "полуполоса соперника тоже убрана (ПК)")
	var hp_node: Node = p1.call("_hud", "H2/HP")
	_check(hp_node != null and bar != null and bar.has_node("MergedRow/MyCol/H2/HP")
		and hp_node == bar.get_node("MergedRow/MyCol/H2/HP"), "_hud() игрока находит HP в общей полосе (ПК)")
	# HP показывается как «текущее/максимум».
	GameSession.start_base_health(100)
	p1.call("on_base_damage", 13)
	var hp_label := hp_node as Label
	_check(hp_label != null and hp_label.text == "87/100", "HP в полосе — «87/100» (%s)" % (hp_label.text if hp_label else "—"))
	scene.queue_free()
	await get_tree().process_frame

