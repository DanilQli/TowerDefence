extends Node

## Атакующий зонд: кормит игру битыми сейвами, враждебными облачными
## снимками и экстремальными значениями. Успех = нет SCRIPT ERROR в логе
## и инварианты ниже. Запуск:
##   godot --headless --path . res://Tests/adversarial_probe.tscn

const SKIN_CATALOG_SCRIPT = preload("res://Systems/SkinCatalog.gd")

var failures: Array[String] = []
var case_count := 0


func _ready() -> void:
	await get_tree().process_frame
	_run_save_corruption()
	_run_merge_attacks()
	_run_catalog_integrity()
	_run_wave_attacks()
	_run_glory_attacks()
	_run_roundtrip()
	_run_sync_trigger_rules()
	print("ADV_DONE cases=", case_count, " failures=", failures.size())
	for f in failures:
		print("ADV_FAILURE ", f)
	get_tree().quit(1 if not failures.is_empty() else 0)


func _check(cond: bool, label: String) -> void:
	case_count += 1
	if cond:
		print("ADV_OK ", label)
	else:
		failures.append(label)
		print("ADV_FAIL ", label)


func _write_save_text(content: String) -> void:
	var f := FileAccess.open(DataManager.save_path(), FileAccess.WRITE)
	if f != null:
		f.store_string(content)
		f.close()


func _load_and_check_invariants(label: String) -> void:
	DataManager.load_game_data()
	var data_ok: bool = typeof(DataManager.data) == TYPE_DICTIONARY
	var resources_ok: bool = data_ok and typeof(DataManager.data.get("Resources")) == TYPE_DICTIONARY
	print("ADV_NOTE ", label, " money=", DataManager.data_money,
		" diamond=", DataManager.data_diamond, " token=", DataManager.data_token)
	_check(data_ok and resources_ok, label + ": data/Resources dictionaries")
	_check(DataManager.data_money >= 0, label + ": money >= 0")
	_check(DataManager.data_diamond >= 0, label + ": diamond >= 0")
	_check(DataManager.data_token >= 0, label + ": token >= 0")


## Новая модель триггеров (2026-12-27): автосинхронизации больше нет вообще;
## локальные изменения всегда помечаются грязными и уходят на игровой сервер
## сразу; Firebase автоматика не трогает никогда.
func _run_sync_trigger_rules() -> void:
	_check(not ProgressSync.has_method("is_auto_sync_enabled"), "sync-trigger: is_auto_sync_enabled удалён")
	_check(not ProgressSync.has_method("set_auto_sync_enabled"), "sync-trigger: set_auto_sync_enabled удалён")
	# Легаси-ключ cloud_auto_sync=false в старом сейве не должен ничего выключать.
	var sg: Variant = DataManager.data.get("SettingsGame", {})
	if sg is Dictionary:
		(sg as Dictionary)["cloud_auto_sync"] = false
		DataManager.data["SettingsGame"] = sg
	ProgressSync.set("_dirty", false)
	ProgressSync.mark_dirty()
	_check(bool(ProgressSync.get("_dirty")), "sync-trigger: mark_dirty работает при легаси cloud_auto_sync=false")
	_check(float(ProgressSync.get("_debounce_left")) <= 0.0, "sync-trigger: mark_dirty ставит немедленную отправку (debounce<=0)")
	ProgressSync.set("_dirty", false)
	ProgressSync.set("_debounce_left", 0.0)
	# Автоматический путь без аккаунта: честный no_account, без падений и без Firebase.
	var gen := int(ProgressSync.get("session_generation"))
	var res: Dictionary = await ProgressSync._push_progress_result(false, gen, -1, "", false)
	_check(str(res.get("error", "")) == "no_account", "sync-trigger: AUTO push без аккаунта -> no_account (" + str(res.get("error", "")) + ")")
	var mres: Dictionary = await ProgressSync.upload_progress_manually()
	_check(str(mres.get("error", "")) == "no_account", "sync-trigger: ручная загрузка без аккаунта -> no_account (" + str(mres.get("error", "")) + ")")
	await ProgressSync.push_progress()
	_check(true, "sync-trigger: push_progress() без аккаунта не падает")


func _run_save_corruption() -> void:
	var text_cases: Array = [
		["empty", ""],
		["garbage", "not json at all {{{"],
		["array_root", "[]"],
		["string_root", '"just a string"'],
		["number_root", "42"],
		["null_root", "null"],
		["bool_root", "true"],
		["resources_poison", '{"Resources":{"money":"oops","diamond":[1,2],"token":{"x":1},"critical_damage":"high"}}'],
		["resources_negative", '{"Resources":{"money":-500,"diamond":-1,"token":-9,"critical_damage":3}}'],
		["resources_float", '{"Resources":{"money":12.9,"diamond":7.0}}'],
		["resources_huge", '{"Resources":{"money":1e308,"diamond":1e308}}'],
		["resources_bool", '{"Resources":{"money":true,"diamond":false}}'],
		["resources_array", '{"Resources":[1,2,3]}'],
		["turret_poison", '{"Turrets":{"Turret_1T1":{"level":"max","cards":-5,"have":"yes","ability":"nope"}}}'],
		["turret_unknown_huge", '{"Turrets":{"Turret_99T1":{"have":true,"level":999,"cards":999999999}}}'],
		["tasks_poison", '{"Tasks":{"win_several_times":"oops","count_end_game":"many","count_spend_money":-7}}'],
		["tasks_root_string", '{"Tasks":"oops"}'],
		["glory_root_string", '{"PathOfGlory":"oops"}'],
		["promotion_root_string", '{"Promotion":"oops"}'],
		["ability_flags_poison", '{"Turrets":{"Turret_19T1":{"have":true,"ability":["yes",1,null]}}}'],
		["deep_nesting", '{"Resources":{"money":5},"a":' + "[".repeat(3000) + "]".repeat(3000) + "}"],
	]
	for entry in text_cases:
		var label: String = entry[0]
		print("ADV_CASE ", label)
		_write_save_text(entry[1])
		_load_and_check_invariants(label)
	# Бинарный мусор вместо JSON.
	print("ADV_CASE binary_garbage")
	var bytes := PackedByteArray()
	for r in range(40):
		for b in range(256):
			bytes.append(b)
	var bf := FileAccess.open(DataManager.save_path(), FileAccess.WRITE)
	if bf != null:
		bf.store_buffer(bytes)
		bf.close()
	_load_and_check_invariants("binary_garbage")


func _run_merge_attacks() -> void:
	var local := {
		"Resources": {"money": 100, "diamond": 5},
		"Turrets": {"Turret_1T1": {"level": 3, "cards": 4}},
	}
	var clouds: Array = [
		{"Resources": {"money": -100}},
		{"Resources": {"money": "rich", "diamond": [1, 2]}},
		{"Resources": "oops"},
		{"Resources": 42},
		{"Resources": {"money": null}},
		{"Resources": {"money": 1000000000000000000}},
		{"Turrets": {"Turret_1T1": {"level": 999, "cards": -3}}},
		{"Turrets": "oops"},
		{"Skins": {"owned": {"Turret_20T1": ["xp2"]}, "selected": {"Turret_20T1": "xp2"}}},
		{},
		{"Resources": 1e308},
	]
	for i in range(clouds.size()):
		print("ADV_CASE merge_", i)
		var merged: Dictionary = ProgressSync.merge_progress(
			local.duplicate(true), clouds[i], 100, 200, true)
		_check(typeof(merged) == TYPE_DICTIONARY, "merge_%d returns Dictionary" % i)
		var res: Variant = merged.get("Resources")
		if typeof(res) == TYPE_DICTIONARY:
			print("ADV_NOTE merge_", i, " money=", res.get("money"))
	# apply_snapshot враждебного снимка не должен ломать DataManager.
	print("ADV_CASE apply_snapshot_poison")
	_write_save_text('{"Resources":{"money":100,"diamond":1}}')
	DataManager.load_game_data()
	var ok: bool = ProgressSync.apply_snapshot(
		{"Resources": {"money": "rich", "diamond": -50}}, 999999, true)
	print("ADV_NOTE apply_snapshot result=", ok, " money=", DataManager.data_money)
	_check(DataManager.data_money >= 0, "apply_snapshot_poison: money >= 0 after")
	_check(DataManager.data_diamond >= 0, "apply_snapshot_poison: diamond >= 0 after")


func _run_catalog_integrity() -> void:
	print("ADV_CASE catalog_integrity")
	var skins_table: Dictionary = SKIN_CATALOG_SCRIPT.SKINS
	var total := 0
	var broken: Array[String] = []
	for tower_id in skins_table.keys():
		var per_tower: Dictionary = skins_table[tower_id]
		for skin_id in per_tower.keys():
			var entry: Dictionary = per_tower[skin_id]
			var art_raw: Variant = entry.get("art", [])
			var art: Array = []
			if art_raw is Array:
				art = art_raw
			elif art_raw is String:
				art = [art_raw]
			var level_map: Array = entry.get("level_map", [])
			for p in art:
				total += 1
				var path := String(p)
				if not ResourceLoader.exists(path) or load(path) == null:
					broken.append(path)
			for v in level_map:
				if int(v) < 0 or int(v) >= art.size():
					broken.append("OOB level_map %s/%s=%s art=%d" % [tower_id, skin_id, v, art.size()])
	for b in broken:
		print("ADV_BROKEN ", b)
	_check(broken.is_empty(), "catalog integrity (%d art paths)" % total)
	# Наши новые скины: 6 образов Echoarchive по 8 стадий, Затмение — 8.
	# Проверяем сырую таблицу SKINS ("default" через get_skin даёт {}, это дизайн.)
	var t20_table: Dictionary = skins_table.get("Turret_20T1", {})
	for skin_id in ["skin_01", "skin_02", "skin_03"]:
		var e20: Dictionary = t20_table.get(skin_id, {})
		_check(e20.get("art", []).size() == 8, "turret_20/%s has 8 stages" % skin_id)
	# "default" у T20 в таблице нет — его арт лежит папкой turret_20/default.
	var default_ok := true
	for i in range(1, 9):
		if not ResourceLoader.exists("res://Assets/TowerSkins/turret_20/default/stage_%02d.png" % i):
			default_ok = false
	_check(default_ok, "turret_20/default folder has 8 stages")
	for mx_id in ["xp1", "xp2"]:
		var mx20: Dictionary = SKIN_CATALOG_SCRIPT.mastery_skin("Turret_20T1", mx_id)
		var mx20_art: Variant = mx20.get("art")
		_check(mx20_art is Array and mx20_art.size() == 8, "turret_20/%s mastery has 8 stages" % mx_id)
	var t19_table: Dictionary = skins_table.get("Turret_19T1", {})
	var ecl: Dictionary = SKIN_CATALOG_SCRIPT.mastery_skin("Turret_19T1", "xp1")
	var ecl_art: Variant = ecl.get("art")
	_check(ecl_art is Array and ecl_art.size() == 8, "turret_19/xp1 Eclipse has 8 stages")


func _run_wave_attacks() -> void:
	for n in [-1, 0, 1, 5, 1000, 100000]:
		print("ADV_CASE generate_wave_", n)
		var w: Array = WaveGenerator.generate_wave(n, null)
		_check(w is Array, "generate_wave(%d) returned Array" % n)
	for label in ["text", "number", "null", "dict"]:
		print("ADV_CASE waves_default_", label)
	var poisons: Array = ["oops", 42, null, {"a": 1}]
	for poison in poisons:
		WaveGenerator.generate_default_waves(poison)
	_check(true, "generate_default_waves poisons survived (see SCRIPT ERROR gate)")


func _run_glory_attacks() -> void:
	var stage_count: int = mini(GameConstants.NUMBER_EXPERIENCE_GLORY.size(),
		GameConstants.ID_GIFT_GLORY.size())
	print("ADV_CASE glory_huge_level")
	_write_save_text('{"PathOfGlory":{"level":999999,"progress":-50}}')
	DataManager.load_game_data()
	print("ADV_NOTE glory_level=", DataManager.glory_level, " stage_count=", stage_count)
	_check(DataManager.glory_level <= stage_count, "glory level clamped")
	_check(DataManager.glory_level >= 0, "glory level >= 0")
	print("ADV_CASE glory_text_level")
	_write_save_text('{"PathOfGlory":{"level":"max","progress":"soon"}}')
	DataManager.load_game_data()
	_check(DataManager.glory_level >= 0 and DataManager.glory_level <= stage_count,
		"glory text level sane")


func _run_roundtrip() -> void:
	print("ADV_CASE roundtrip_int64")
	DataManager.load_game_data()
	DataManager.data_money = 4503599627370496
	DataManager.write_file()
	DataManager.load_game_data()
	print("ADV_NOTE roundtrip money=", DataManager.data_money)
	_check(DataManager.data_money == 4503599627370496, "2^52 exact roundtrip")
	DataManager.data_money = 9223372036854775807
	DataManager.write_file()
	DataManager.load_game_data()
	_check(DataManager.data_money >= 0, "int64 max does not go negative")
	print("ADV_CASE roundtrip_negative")
	DataManager.data_money = -5
	DataManager.write_file()
	DataManager.load_game_data()
	_check(DataManager.data_money >= 0, "negative money clamped on load")
	# Чистый сейв в конце — чтобы зонд не оставлял после себя мусор.
	DataManager.data_money = 0
	DataManager.write_file()
