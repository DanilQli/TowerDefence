extends Node
## Свип компиляции: load() каждого скрипта проекта, счёт ошибок.
## Запуск СЦЕНОЙ (tools/compile_all.tscn) — только так регистрируются автолоады.

func _ready() -> void:
	var checked := 0
	var errors := 0
	var files: Array[String] = []
	_collect("res://", files)
	files.sort()
	for f in files:
		checked += 1
		var res = load(f)
		if res == null:
			errors += 1
			print("COMPILE_FAIL ", f)
	print("COMPILE_ALL checked=", checked, " errors=", errors)
	get_tree().quit(0 if errors == 0 else 1)

func _collect(base: String, out: Array[String]) -> void:
	var d := DirAccess.open(base)
	if d == null:
		return
	d.list_dir_begin()
	var name := d.get_next()
	while name != "":
		if name.begins_with("."):
			name = d.get_next()
			continue
		var p := base.path_join(name)
		if d.current_is_dir():
			if name in ["addons", ".godot", "tools", "docs", "Files"]:
				name = d.get_next()
				continue
			_collect(p + "/", out)
		elif name.ends_with(".gd") and not name.ends_with(".uid"):
			out.append(p)
		name = d.get_next()
