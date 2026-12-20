extends SceneTree
## Проверка спецификации WaveGenerator:
##  - врагов = min(18 + wave_number, 20), первый выходит на t=0;
##  - спавн-окно WAVE_DURATION (20с): враги внутри окна, босс строго в конце;
##  - босс после КАЖДОЙ волны;
##  - перерыв между волнами WAVE_BREAK (3с).
## Запуск: godot --headless --path . -s Tests/wave_gen_check.gd  (exit 0 = ОК)

const WAVES: Array[int] = [1, 2, 3, 7, 8, 19, 20, 50, 100]
const EPS := 0.001

func _init() -> void:
	_run.call_deferred()

func _run() -> void:
	await process_frame
	var fails: Array[String] = []
	# -s скрипты не видят автолоад-идентификаторы при компиляции — берём через runtime
	var gen: Node = root.get_node("WaveGenerator")
	var consts: Dictionary = gen.get_script().get_script_constant_map()
	var wave_break: float = float(consts.get("WAVE_BREAK", -1.0))
	var wave_duration: float = float(consts.get("WAVE_DURATION", -1.0))

	if absf(wave_break - 3.0) > EPS:
		fails.append("WAVE_BREAK = %s, want 3.0" % str(wave_break))
	if absf(wave_duration - 20.0) > EPS:
		fails.append("WAVE_DURATION = %s, want 20.0" % str(wave_duration))

	for wave_number in WAVES:
		var want_count: int = mini(28 + wave_number, 30)
		for attempt in 5:
			var wave: Array = gen.generate_wave(wave_number)
			var enemies: Array = []
			var bosses: Array = []
			for unit in wave:
				if str(unit[0]).begins_with("BOSS_"):
					bosses.append(unit)
				else:
					enemies.append(unit)
			# счётчик врагов
			if enemies.size() != want_count:
				fails.append("wave %d: %d enemies, want %d" % [wave_number, enemies.size(), want_count])
			# босс после каждой волны
			if bosses.is_empty():
				fails.append("wave %d: no boss" % wave_number)
			# боссы — строго в конце массива (после всех врагов)
			var first_boss_idx: int = wave.find(bosses[0]) if not bosses.is_empty() else -1
			if first_boss_idx != enemies.size():
				fails.append("wave %d: bosses not at end (idx=%d, enemies=%d)"
						% [wave_number, first_boss_idx, enemies.size()])
			# тайминг: симулируем spawn-код (спавн, затем ждём delay)
			var t: float = 0.0
			var boss_time := -1.0
			var last_enemy_time := -1.0
			for unit in wave:
				var delay: float = float(unit[1])
				if delay < -EPS:
					fails.append("wave %d: negative delay %s on %s" % [wave_number, str(delay), str(unit[0])])
					break
				if str(unit[0]).begins_with("BOSS_"):
					if boss_time < 0.0:
						boss_time = t
				else:
					last_enemy_time = t
				t += delay
			# окно: враги строго внутри, босс ровно в конце окна
			if last_enemy_time > wave_duration - EPS + 0.01:
				fails.append("wave %d: last enemy at %.2f > window %.1f"
						% [wave_number, last_enemy_time, wave_duration])
			if boss_time < 0.0 or absf(boss_time - wave_duration) > 0.11:
				fails.append("wave %d: boss at %s, want %.1f" % [wave_number, str(boss_time), wave_duration])
			# последний враг раньше босса
			if last_enemy_time >= boss_time - EPS and boss_time >= 0.0:
				fails.append("wave %d: last enemy (%.2f) not before boss (%.2f)"
						% [wave_number, last_enemy_time, boss_time])
	# разброс спавн-времён: враги не все в одном месте (для средней волны)
	var wave: Array = gen.generate_wave(10)
	var times: Array[float] = []
	var t2: float = 0.0
	for unit in wave:
		if str(unit[0]).begins_with("BOSS_"):
			break
		times.append(t2)
		t2 += float(unit[1])
	var spread: float = times[times.size() - 1] - times[0]
	if spread < 5.0:
		fails.append("spawn times not spread (first..last = %.2fs)" % spread)

	if fails.is_empty():
		print("WAVE_GEN_CHECK OK (waves=%d)" % WAVES.size())
		quit(0)
	else:
		for f in fails:
			print("WAVE_FAIL: " + f)
		quit(1)
