extends Node2D
## Проба: какая ветка эффекта реально срабатывает при ударе ракеты.
## Запуск СЦЕНОЙ: res://tools/fx_probe.tscn (корень = Map, чтобы _find_fx_parent нашёл Map).

const CombatFX = preload("res://Systems/CombatFX.gd")
const ENEMY_SCENE := preload("res://Scenes/Enemies/Enemy_1.tscn")
const IMPACT1_SCRIPT := preload("res://Scenes/SupportScenes/ProjecttileImpact_1.gd")

var fails: Array[String] = []

func _ready() -> void:
	await get_tree().process_frame

	# 1) Ракета из фабрики (как это делает BuildController)
	var rocket: TowerBase = TurretFactory.create_turret("Turret_2T1", Vector2.ZERO)
	if rocket == null:
		_fail("factory_null")
		return
	add_child(rocket)
	await get_tree().process_frame

	var tid: Variant = rocket.get("turret_id")
	var fx: String = "no_method"
	if rocket.has_method("get_fx_style"):
		fx = str(rocket.get_fx_style())
	print("FX_PROBE rocket turret_id=", tid, " type=", rocket.type, " id=", rocket.id, " fx_style=", fx)
	if tid != "Turret_2T1":
		_fail("turret_id=" + str(tid))
	if fx != "area":
		_fail("fx_style=" + fx)

	# 2) Враг-мишень
	var en: Node = ENEMY_SCENE.instantiate()
	en.set("hp", 999999.0)
	add_child(en)
	await get_tree().process_frame

	# 3) Удар ракетой: on_hit(dmg, type_explosion=0, type_attack=AREA, tower)
	en.on_hit(10.0, 0, GameConstants.TowerType.AREA, rocket)
	var impacts_now := _count_impact_sprites()
	await get_tree().process_frame

	var burst := 0
	var rocket_fx := 0
	for n in get_tree().get_nodes_in_group("combat_fx_transient"):
		if n is CombatFX.RocketImpactFX:
			rocket_fx += 1
		elif n is CombatFX.HitBurstFX:
			burst += 1
	var impacts := _count_impact_sprites()
	print("FX_PROBE area_hit: RocketImpactFX=", rocket_fx, " HitBurstFX=", burst, " impact_sprites=", impacts_now, " impact_sprites_after=", _count_impact_sprites())
	if rocket_fx < 1:
		_fail("no_RocketImpactFX")
	if burst > 0:
		_fail("unexpected_HitBurstFX_on_area")

	# 4) Контроль: удар обычным оружием (GUN) — ожидаем жёлтый всплеск HitBurstFX
	var gun: TowerBase = TurretFactory.create_turret("Turret_1T1", Vector2.ZERO)
	if gun == null:
		_fail("gun_factory_null")
		return
	add_child(gun)
	await get_tree().process_frame
	print("FX_PROBE gun_tower fx_style=", str(gun.get_fx_style()) if gun.has_method("get_fx_style") else "no_method")
	var en2: Node = ENEMY_SCENE.instantiate()
	en2.set("hp", 999999.0)
	add_child(en2)
	await get_tree().process_frame
	en2.on_hit(10.0, 0, GameConstants.TowerType.GUN, gun)
	await get_tree().process_frame
	var burst2 := 0
	var rocket_fx2 := 0
	for n in get_tree().get_nodes_in_group("combat_fx_transient"):
		if n is CombatFX.RocketImpactFX:
			rocket_fx2 += 1
		elif n is CombatFX.HitBurstFX:
			burst2 += 1
	print("FX_PROBE gun_hit(control): HitBurstFX=", burst2, " RocketImpactFX=", rocket_fx2)
	if burst2 < 1:
		_fail("control_no_HitBurst")

	if fails.is_empty():
		print("FX_PROBE_ALL_PASS")
		get_tree().quit(0)
	else:
		print("FX_PROBE_FAILS ", fails)
		get_tree().quit(1)

func _count_impact_sprites() -> int:
	var cnt := 0
	for n in _all_nodes(self):
		if n is AnimatedSprite2D and (n as AnimatedSprite2D).get_script() == IMPACT1_SCRIPT:
			cnt += 1
	return cnt

func _all_nodes(root: Node) -> Array:
	var out: Array = []
	var stack: Array = [root]
	while not stack.is_empty():
		var n: Node = stack.pop_back()
		out.append(n)
		for c in n.get_children():
			stack.append(c)
	return out

func _fail(msg: String) -> void:
	fails.append(msg)
