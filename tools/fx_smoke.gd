extends Node
## Смоук: инстанцировать все49 fx-классов, прогнать кадр, освободить.
func _ready() -> void:
	var dir := DirAccess.open("res://Systems/fx")
	var names: Array[String] = []
	dir.list_dir_begin()
	var n := dir.get_next()
	while n != "":
		if n.ends_with(".gd") and not n.ends_with(".uid"):
			names.append(n)
		n = dir.get_next()
	names.sort()
	var ok := 0
	var fail := 0
	for f in names:
		var script = load("res://Systems/fx/" + f)
		if script == null:
			print("FX_LOAD_FAIL ", f)
			fail += 1
			continue
		var inst = script.new()
		if inst == null:
			print("FX_NEW_FAIL ", f)
			fail += 1
			continue
		add_child(inst)
		ok += 1
	await get_tree().process_frame
	await get_tree().process_frame
	print("FX_SMOKE ok=", ok, " fail=", fail)
	get_tree().quit(0 if fail == 0 else 1)
