# Tests/WaveRulesTests.gd
## Правила генерации волн: окаменение не раньше 8-й волны, с 20-й — иногда два
## босса, второй выбирается только из разрешённых, у каждой сессии свой набор.
## Запуск: Tests/run_wave_tests.sh
extends Node

const WAVES_TO_CHECK: int = 240

var _failures: int = 0
var _checks: int = 0


func _check(condition: bool, label: String) -> void:
	_checks += 1
	if condition:
		print("  ok: ", label)
	else:
		_failures += 1
		printerr("  FAIL: ", label)


func _bosses_of(wave: Array) -> Array:
	var out: Array = []
	for unit in wave:
		if unit is Array and (unit as Array).size() >= 1:
			var unit_name := str((unit as Array)[0])
			if unit_name.begins_with("BOSS_"):
				out.append(unit_name)
	return out


func _generate(seed_value: int, count: int = WAVES_TO_CHECK) -> Array:
	var gen = load("res://Systems/WaveGenerator.gd").new()
	var rng := RandomNumberGenerator.new()
	rng.seed = seed_value
	var waves: Array = []
	for i in range(count):
		waves.append(gen.generate_wave(i + 1, rng))
	gen.free()
	return waves


func _ready() -> void:
	print("=== Wave rules tests ===")
	await get_tree().process_frame
	_test_petrify_not_early()
	_test_double_boss_after_25()
	_test_seed_determinism()
	_test_generator_rules_constant()

	print("=== checks: %d, failures: %d ===" % [_checks, _failures])
	if _failures == 0:
		print("WAVE_TESTS PASS")
	else:
		print("WAVE_TESTS FAIL")
	get_tree().quit(0 if _failures == 0 else 1)


func _test_petrify_not_early() -> void:
	var waves: Array = _generate(2024)
	var early_hits: Array = []
	for i in range(mini(7, waves.size())):
		var bosses: Array = _bosses_of(waves[i])
		if bosses.has("BOSS_1"):
			early_hits.append(i + 1)
	_check(early_hits.is_empty(), "Каменный голем (окаменение) не появляется до 8-й волны (нарушения: %s)" % str(early_hits))

	var first_wave_with_1: int = -1
	for i in range(waves.size()):
		if _bosses_of(waves[i]).has("BOSS_1"):
			first_wave_with_1 = i + 1
			break
	_check(first_wave_with_1 >= 8, "первое появление окаменения — волна %d (>= 8)" % first_wave_with_1)


func _test_double_boss_after_25() -> void:
	var waves: Array = _generate(777)
	var tail_total: int = 0
	var pairs: int = 0
	var banned_hits: Array = []
	for i in range(WaveGenerator.DOUBLE_BOSS_FROM_WAVE - 1, waves.size()):
		tail_total += 1
		var bosses: Array = _bosses_of(waves[i])
		if bosses.size() < 2:
			continue
		pairs += 1
		var second := str(bosses[1])
		if str(bosses[0]) == second:
			banned_hits.append("волна %d: двойник %s" % [i + 1, second])
		for banned in WaveGenerator.DOUBLE_BOSS_BANNED:
			if second == "BOSS_" + str(banned):
				banned_hits.append("волна %d: запрещённый второй %s" % [i + 1, second])
	_check(banned_hits.is_empty(), "вторым боссом не идут запрещённые (нарушения: %s)" % str(banned_hits))

	var ratio: float = float(pairs) / float(maxi(1, tail_total))
	_check(ratio > 0.15 and ratio < 0.45,
		"с 20-й волны пары боссов примерно в 30%% случаев (получилось %.0f%% на %d волнах)" % [ratio * 100.0, tail_total])

	var early_pairs: Array = []
	for i in range(mini(WaveGenerator.DOUBLE_BOSS_FROM_WAVE - 1, waves.size())):
		if _bosses_of(waves[i]).size() > 1:
			early_pairs.append(i + 1)
	_check(early_pairs.is_empty(), "до 20-й волны пар боссов нет (нарушения: %s)" % str(early_pairs))


func _test_seed_determinism() -> void:
	var a: Array = _generate(424242, 40)
	var b: Array = _generate(424242, 40)
	var c: Array = _generate(424243, 40)
	_check(a == b, "одинаковый сид — одинаковые волны (нужно для PvP)")
	_check(a != c, "другой сид — другие волны (каждая сессия уникальна)")


func _test_generator_rules_constant() -> void:
	_check(WaveGenerator.PETRIFY_MIN_WAVE == 8, "правило: окаменение с 8-й волны")
	_check(WaveGenerator.DOUBLE_BOSS_FROM_WAVE == 20, "правило: пары с 20-й волны")
	_check(is_equal_approx(WaveGenerator.DOUBLE_BOSS_CHANCE, 0.30), "правило: шанс пары 30%")
	var banned: Array = WaveGenerator.DOUBLE_BOSS_BANNED
	_check(banned.has(13) and banned.has(7), "в запрете самые сильные: Дракон (13), Пожиратель (7)")
	_check(banned.has(4) and banned.has(11), "в запрете призыватели: BOSS_4 и BOSS_11")
	_check(banned.has(1), "в запрете окаменение: BOSS_1")
