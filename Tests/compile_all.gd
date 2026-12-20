extends SceneTree

## Компилирует все скрипты проекта.
## Запуск: godot --headless --path . -s Tests/compile_all.gd
## Exit 0 — все скрипты компилируются, exit 1 — есть ошибки.
##
## Загрузка откладывается на первый кадр: автолоады регистрируют свои
## глобальные имена (AudioManager, GameSession и т.д.) при старте, и скрипты
## с их ссылками компилируются без ложных ошибок. load() возвращает ресурс
## даже у скрипта с ошибками, поэтому проверяем can_instantiate().

const SKIP_DIRS: PackedStringArray = [".godot"]

var _done := false


func _process(_delta: float) -> bool:
	if _done:
		return false
	_done = true

	var total := 0
	var failed: Array[String] = []
	var stack: Array[String] = ["res://"]
	while not stack.is_empty():
		var dir_path: String = stack.pop_back()
		var dir := DirAccess.open(dir_path)
		if dir == null:
			continue
		dir.list_dir_begin()
		var entry := dir.get_next()
		while entry != "":
			if entry.begins_with("."):
				entry = dir.get_next()
				continue
			var full := dir_path.path_join(entry)
			if dir.current_is_dir():
				if not (entry in SKIP_DIRS):
					stack.append(full)
			elif entry.ends_with(".gd"):
				total += 1
				var res = load(full)
				if res == null:
					failed.append(full + " (load returned null)")
				elif res is GDScript and not (res as GDScript).can_instantiate():
					failed.append(full + " (compile error)")
			entry = dir.get_next()
		dir.list_dir_end()

	print("COMPILE_ALL: %d scripts, %d failed" % [total, failed.size()])
	for f in failed:
		print("  FAILED: ", f)
	quit(1 if failed.size() > 0 else 0)
	return false
