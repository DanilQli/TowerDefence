extends Node
# Runtime-верификация %-сайтов: для каждой записи из pct_verify.json
# инстанцирует сцену, находит узел скрипта и проверяет, что get_node_or_null("%X")
# резолвится в ПОМЕЧЕННЫЙ узел и совпадает с узлом, на который указывал ОРИГИНАЛЬНЫЙ путь.
func _ready() -> void:
	var f := FileAccess.open("res://tools/pct_verify.json", FileAccess.READ)
	if f == null:
		print("PCT_VERIFY_ALL_FAIL cannot_open_json")
		get_tree().quit(1)
		return
	var data = JSON.parse_string(f.get_as_text())
	var by_tscn := {}
	for e in data:
		if not by_tscn.has(e["tscn"]):
			by_tscn[e["tscn"]] = []
		by_tscn[e["tscn"]].append(e)
	var pass_n := 0
	var fails := []
	for tscn_res in by_tscn:
		var ps = load(tscn_res)
		if ps == null or not (ps is PackedScene):
			fails.append([tscn_res, "load_fail", ""])
			continue
		var root = ps.instantiate()
		for e in by_tscn[tscn_res]:
			var sn: Node = root
			if e["node_full"] != "":
				sn = root.get_node_or_null(e["node_full"])
			if sn == null:
				fails.append([e["site"], "script_node_missing", e["node_full"]])
				continue
			var scr = sn.get_script()
			if scr == null or scr.resource_path != e["script"]:
				fails.append([e["site"], "script_mismatch",
					"null" if scr == null else str(scr.resource_path)])
				continue
			var found = sn.get_node_or_null("%" + str(e["final"]))
			if found == null:
				fails.append([e["site"], "null_resolution", str(e["final"])])
				continue
			if e["expect"] != null:
				var exp = root.get_node_or_null(str(e["expect"]))
				if exp == null:
					fails.append([e["site"], "expect_missing", str(e["expect"])])
					continue
				if found != exp:
					fails.append([e["site"], "wrong_flagged_target",
						str(e["expect"]) + " got:" + str(found.name)])
					continue
			if e["intended"] != null:
				var intl = root.get_node_or_null(str(e["intended"]))
				if intl == null:
					fails.append([e["site"], "intended_missing", str(e["intended"])])
					continue
				if found != intl:
					fails.append([e["site"], "intended_mismatch",
						str(e["intended"]) + " got:" + str(found.name)])
					continue
			pass_n += 1
		root.free()
	print("PCT_VERIFY pass=", pass_n, " fail=", fails.size())
	for x in fails:
		print("PCT_VERIFY_FAIL ", x)
	print("PCT_VERIFY_ALL_", "PASS" if fails.is_empty() else "FAIL")
	get_tree().quit(0 if fails.is_empty() else 1)
