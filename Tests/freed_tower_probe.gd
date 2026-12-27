extends SceneTree
## Регресс-тест бага «Trying to cast a freed object» (MobileAIController):
## в built_towers остаётся ссылка на освобождённую башню (мердж синтеза,
## продажа, удаление) — чтение словаря не должно падать на касте и должно
## вычищать мёртвые записи.
## Запуск: godot --headless --path . -s Tests/freed_tower_probe.gd (exit 0 = ОК)

func _init() -> void:
	_run.call_deferred()

func _run() -> void:
	await process_frame
	var fails: Array[String] = []
	# load в рантайме: класс ссылается на автолоады (GameSession, SpellCatalog),
	# которые регистрируются только после инициализации дерева
	var maic_script: GDScript = load("res://Scenes/Mobile/Controllers/MobileAIController.gd")
	if maic_script == null or not maic_script.can_instantiate():
		print("PROBE FAIL: MobileAIController failed to load")
		quit(1)
		return
	var c: Node = maic_script.new()

	# 1) freed-запись в _run_tower_micro (главный путь — каждые0.38с боя)
	var cell1 := Vector2i(3, 4)
	var d1 := Node.new()
	c.built_towers[cell1] = d1
	d1.free()
	c._run_tower_micro()
	if c.built_towers.has(cell1):
		fails.append("_run_tower_micro: freed entry not erased")

	# 2) freed-запись в _execute_upgrade
	var d2 := Node.new()
	c.built_towers[Vector2i(5, 6)] = d2
	d2.free()
	c._execute_upgrade({"x": 5, "y": 6})
	if c.built_towers.has(Vector2i(5, 6)):
		fails.append("_execute_upgrade: freed entry not erased")

	# 3) freed-запись в _execute_sell
	var d3 := Node.new()
	c.built_towers[Vector2i(7, 8)] = d3
	d3.free()
	c._execute_sell({"x": 7, "y": 8})
	if c.built_towers.has(Vector2i(7, 8)):
		fails.append("_execute_sell: freed entry not erased")

	# 4) живая запись НЕ должна вычищаться (ложное срабатывание проверки)
	var live := Node.new()
	c.built_towers[Vector2i(9, 10)] = live
	c._run_tower_micro()
	if not c.built_towers.has(Vector2i(9, 10)):
		fails.append("_run_tower_micro: live entry wrongly erased")
	live.free()

	c.free()
	if fails.is_empty():
		print("FREED_TOWER_PROBE OK")
		quit(0)
	else:
		for f in fails:
			print("PROBE FAIL: " + f)
		quit(1)
