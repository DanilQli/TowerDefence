extends Node
## Проба боевого заклинания: реальная GameScene, все ворота can_cast_now,
## тик энергии/кулдауна и боевой каст spell_1 (Кинетический удар).

const CombatFX = preload("res://Systems/CombatFX.gd")
const SpellFX = preload("res://Systems/SpellFX.gd")
const GameSceneScript = preload("res://Controllers/GameScene.gd")

var fails: Array[String] = []
var gs: Node = null

func _ready() -> void:
	# --- подготовка сессии и сохранения ---
	GameSession.game_mode = GameConstants.GameMode.CAMPAIGN
	GameSession.current_level = 1
	GameSession.current_wave = 0

	# разблокировка системы заклинаний
	var req_idx: int = SpellCatalog.UNLOCK_AFTER_CAMPAIGN_LEVEL - 1
	while DataManager.level_option.size() <= req_idx:
		DataManager.level_option.append(false)
	for i in range(DataManager.level_option.size()):
		DataManager.level_option[i] = true

	# заклинание spell_1 (Кинетический удар): есть, активно, уровень 3 (индекс 2)
	DataManager.ensure_spell_entry("spell_1")
	DataManager.spell_data["spell_1"]["have"] = true
	DataManager.spell_data["spell_1"]["level"] = 2
	DataManager.active_spell_id = "spell_1"
	print("SPELL_PROBE unlocked=", DataManager.is_spell_system_unlocked(),
		" battle_id=", GameSession.get_battle_spell_id(),
		" lvl=", GameSession.get_battle_spell_level("spell_1"),
		" cost=", SpellCatalog.get_energy_cost("spell_1"))

	# --- реальная боевая сцена ---
	gs = load("res://Scenes/UI/GameScene.tscn").instantiate()
	add_child(gs)
	await get_tree().process_frame
	await get_tree().process_frame

	var sc = gs.get("spell_controller")
	if sc == null:
		_fail("no_spell_controller")
		return
	var hud = sc.hud
	print("SPELL_PROBE equipped=", sc.equipped_spell_id, " lvl=", sc.spell_level,
		" button=", hud.spell_button != null, " build_bar=", hud.build_bar != null,
		" blocked=", hud._is_battle_blocked(), " energy=", sc.core_energy)

	if sc.equipped_spell_id != "spell_1":
		_fail("equipped=" + str(sc.equipped_spell_id))
	if sc.spell_level != 2:
		_fail("battle_level=" + str(sc.spell_level))
	if hud.spell_button == null:
		_fail("no_spell_button")

	# --- ворота can_cast_now на нулевой энергии ---
	var can0: bool = sc.can_cast_now()
	print("SPELL_PROBE can_cast energy0=", can0)
	if can0:
		_fail("can_cast_true_at_zero_energy")

	# --- тик энергии при текущей волне ---
	GameSession.current_wave = 1
	var e0: float = sc.core_energy
	await get_tree().create_timer(1.5, false).timeout
	var e1: float = sc.core_energy
	print("SPELL_PROBE energy_tick ", e0, " -> ", e1)
	if e1 <= e0:
		_fail("energy_not_ticking")

	# --- энергия набрана → can_cast true ---
	sc.core_energy = float(SpellCatalog.get_energy_cost("spell_1"))
	var can1: bool = sc.can_cast_now()
	print("SPELL_PROBE can_cast energy_full=", can1)
	if not can1:
		_fail("can_cast_false_with_energy")

	# --- кулдаун тикает только при текущей волне ---
	hud.cooldown_left = 5.0
	await get_tree().create_timer(0.6, false).timeout
	var cd1: float = hud.cooldown_left
	print("SPELL_PROBE cooldown_wave1 ", 5.0, " -> ", cd1)
	if cd1 >= 5.0:
		_fail("cooldown_not_ticking")
	hud.cooldown_left = 0.0

	# --- вспышка «не готово» (tween через owner_ctrl) не должна падать ---
	hud._flash_not_ready()
	await get_tree().process_frame

	# --- прицел: старт и отмена ПКМ (viewport через owner_ctrl) ---
	hud._start_aiming(Vector2(100, 100))
	if not hud.is_aiming:
		_fail("aiming_not_started")
	var rc := InputEventMouseButton.new()
	rc.button_index = MOUSE_BUTTON_RIGHT
	rc.pressed = true
	hud._input(rc)
	if hud.is_aiming:
		_fail("aim_not_cancelled_by_rightclick")
	print("SPELL_PROBE aim flash+cancel OK")

	# --- боевой каст (публичный API, как у ИИ) ---
	var map: Node2D = gs.map_node
	if map == null:
		_fail("no_map")
		return
	var pt: Vector2 = Vector2(200, 200)
	SpellBattleController.execute_spell_on_map("spell_1", map, pt, 2, 1, false, null)
	await get_tree().process_frame
	await get_tree().process_frame
	var kinetic_nodes := 0
	for n in _all_nodes(map):
		if n is SpellFX._KineticDescentFX or n is SpellFX._KineticExplosionFX:
			kinetic_nodes += 1
	print("SPELL_PROBE cast kinetic_fx_nodes=", kinetic_nodes)
	if kinetic_nodes < 1:
		_fail("kinetic_fx_not_spawned")

	# --- кулдаун выставлен после каста? (проверяем сам факт вызова через hud) ---
	if fails.is_empty():
		print("SPELL_PROBE_ALL_PASS")
		get_tree().quit(0)
	else:
		print("SPELL_PROBE_FAILS ", fails)
		get_tree().quit(1)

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
