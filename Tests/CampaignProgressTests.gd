## Проверка сохранения прогресса кампании и кнопок финала кампании.
##
## Регрессии, которые ловит тест:
##  1) в серверном режиме (ServerEconomyEnabled) звёзды применялись только в
##     памяти — write_file() не вызывался, и после перезапуска игры уровни
##     снова выглядели непройденными;
##  2) на экране финала кампании кнопки были «Повторить/Выход» и в победе,
##     и в поражении: просили «Выйти/Продолжить» и «Выйти/Повторить».
extends Node

var errors: int = 0


func check(ok: bool, msg: String) -> void:
	if ok:
		print("PASS: ", msg)
	else:
		errors += 1
		printerr("FAIL: ", msg)


func _ready() -> void:
	await get_tree().process_frame
	TranslationServer.set_locale("ru")
	_test_persist_after_server_win()
	_test_buttons_win()
	_test_buttons_lose()
	_test_continue_target()
	if errors == 0:
		print("CAMPAIGN_PROGRESS_TESTS PASS")
	else:
		print("CAMPAIGN_PROGRESS_TESTS FAIL (%d)" % errors)
	get_tree().quit(0 if errors == 0 else 1)


func _test_persist_after_server_win() -> void:
	print("[persist]")
	# Чистое состояние: уровень 4 не пройден.
	DataManager.ensure_campaign_capacity(60)
	DataManager.level_option[3] = false
	DataManager.level_stars[3] = 0
	DataManager.data["LevelOption"]["level"] = DataManager.level_option
	DataManager.data["LevelOption"]["stars"] = DataManager.level_stars
	DataManager.write_file()

	var controller: Node = (load("res://Controllers/GameEndController.gd") as GDScript).new()
	add_child(controller)
	# Это ровно то, что делает серверная ветка финала боя.
	controller.call("_persist_campaign_result", 4, 3, true)
	controller.call("_persist_campaign_result", 4, 1, false)  # поражение не должно стереть зачёт
	controller.queue_free()

	# Читаем с диска, а не из памяти.
	var path := DataManager.save_path()
	var text := FileAccess.get_file_as_string(path)
	check(not text.is_empty(), "файл сохранения существует (%s)" % path)
	var parsed: Variant = JSON.parse_string(text)
	var ok_parse: bool = parsed is Dictionary
	check(ok_parse, "файл сохранения разбирается как JSON")
	if not ok_parse:
		return
	var lvl_opt: Variant = (parsed as Dictionary).get("LevelOption", {})
	check(lvl_opt is Dictionary, "в сейве есть блок LevelOption")
	var levels: Variant = (lvl_opt as Dictionary).get("level", []) if lvl_opt is Dictionary else []
	var stars: Variant = (lvl_opt as Dictionary).get("stars", []) if lvl_opt is Dictionary else []
	var completed: bool = levels is Array and (levels as Array).size() >= 4 and bool((levels as Array)[3])
	var kept_stars: int = int((stars as Array)[3]) if stars is Array and (stars as Array).size() >= 4 else 0
	check(completed, "пройденный уровень 4 записан на диск")
	check(kept_stars == 3, "звёзды уровня 4 на диске = 3 (получено: %d)" % kept_stars)

	# Перезагрузка «как после перезапуска игры».
	DataManager.data = DataManager._create_default_game_data()
	DataManager.load_game_data()
	check(bool(DataManager.level_option[3]), "после перезагрузки уровень 4 всё ещё пройден")
	check(DataManager.get_level_max_stars(4) == 3, "после перезагрузки у уровня 4 три звезды")


func _make_end_scene() -> Control:
	var scene: PackedScene = load("res://Scenes/SupportScenes/end_game_company.tscn")
	var node: Control = scene.instantiate()
	add_child(node)
	return node


func _test_buttons_win() -> void:
	print("[buttons: победа]")
	GameSession.game_mode = GameConstants.GameMode.CAMPAIGN
	GameSession.current_level = 2
	GameSession.base_health = 10
	var controller: Node = (load("res://Controllers/GameEndController.gd") as GDScript).new()
	controller.set("main_scene", self)
	add_child(controller)
	var modal := _make_end_scene()
	controller.call("_configure_end_buttons", modal, true, 2)
	var row := "Panel/MarginContainer/VBoxContainer/HBoxContainer"
	var left := modal.get_node_or_null(row + "/TextureButton_1") as Button
	var right := modal.get_node_or_null(row + "/TextureButton_2") as Button
	check(left != null and right != null, "обе кнопки финала на месте")
	if left != null and right != null:
		var left_lbl := left.get_node_or_null("Label") as Label
		var right_lbl := right.get_node_or_null("Label") as Label
		check(left_lbl.text == tr("KEY_EXIT_MENU"), "слева «Выйти» (получено: %s)" % left_lbl.text)
		check(right_lbl.text == tr("KEY_CONTINUE"), "справа «Продолжить» (получено: %s)" % right_lbl.text)
		check(left.pressed.get_connections().size() > 0, "левая кнопка подключена")
		check(right.pressed.get_connections().size() > 0, "правая кнопка подключена")
	modal.queue_free()
	controller.queue_free()


func _test_buttons_lose() -> void:
	print("[buttons: поражение]")
	GameSession.game_mode = GameConstants.GameMode.CAMPAIGN
	GameSession.current_level = 2
	GameSession.base_health = 0
	var controller: Node = (load("res://Controllers/GameEndController.gd") as GDScript).new()
	controller.set("main_scene", self)
	add_child(controller)
	var modal := _make_end_scene()
	controller.call("_configure_end_buttons", modal, false, 2)
	var row := "Panel/MarginContainer/VBoxContainer/HBoxContainer"
	var left_lbl := (modal.get_node(row + "/TextureButton_1/Label") as Label)
	var right_lbl := (modal.get_node(row + "/TextureButton_2/Label") as Label)
	check(left_lbl.text == tr("KEY_EXIT_MENU"), "слева «Выйти» (получено: %s)" % left_lbl.text)
	check(right_lbl.text == tr("KEY_RETRY"), "справа «Повторить» (получено: %s)" % right_lbl.text)
	modal.queue_free()
	controller.queue_free()


func _test_continue_target() -> void:
	print("[continue]")
	var controller: Node = (load("res://Controllers/GameEndController.gd") as GDScript).new()
	add_child(controller)
	var waves_ok: bool = DataManager.data_wave.get("level_3", []) is Array and not (DataManager.data_wave.get("level_3", []) as Array).is_empty()
	check(waves_ok, "для уровня 3 есть данные волн — «Продолжить» есть куда вести")
	check(int(controller.call("_next_campaign_level", 2)) == 3, "из уровня 2 «Продолжить» ведёт на уровень 3")
	check(int(controller.call("_next_campaign_level", GameConstants.CAMPAIGN_TOTAL_LEVELS)) == 0,
		"после последнего уровня «Продолжить» некуда — уводим на карту")
	controller.queue_free()
