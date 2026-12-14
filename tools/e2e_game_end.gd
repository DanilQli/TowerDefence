## E2E-тест GameEnd: ResultService (правила) + ПК/мобильные контроллеры.
## Запуск СЦЕНОЙ: res://tools/e2e_game_end.tscn (автолоады регистрируются).
## Ловушки, учтённые здесь: санбокс-победа даёт 1 звезду по построению;
## get_tree().current_scene должен иметь дочерний UI (создаём в _ready).
extends Node

const PC_CTRL = preload("res://Controllers/GameEndController.gd")
const MOB_CTRL = preload("res://Scenes/Mobile/Controllers/game_end_controller_mobile.gd")
const RESULT = preload("res://Controllers/ResultService.gd")

var fails: Array[String] = []

func _ready() -> void:
	var ui := Node.new()
	ui.name = "UI"
	add_child(ui)

	# ---- 1. Чистые правила ResultService ----
	_check(RESULT.stars_from_health(10) == 3, "stars 10 -> 3")
	_check(RESULT.stars_from_health(9) == 3, "stars 9 -> 3")
	_check(RESULT.stars_from_health(6) == 2, "stars 6 -> 2")
	_check(RESULT.stars_from_health(5) == 1, "stars 5 -> 1")
	_check(RESULT.stars_from_health(1) == 1, "stars 1 -> 1")
	_check(RESULT.stars_from_health(0) == 0, "stars 0 -> 0")

	var svc = RESULT.new()
	var expect_next: int = 1 if DataManager.data_wave.has("level_1") else 0
	_check(svc.next_campaign_level(0) == expect_next, "next level from 0 -> %d" % expect_next)
	_check(svc.next_campaign_level(GameConstants.CAMPAIGN_TOTAL_LEVELS) == 0, "next level at cap -> 0")

	# У TasksManager.pop_at(0) в tasks() должен быть запас элементов.
	while TasksManager.win_several_times.size() < 8:
		TasksManager.win_several_times.append(0)

	# ---- 2. Кампания (ПК): first-clear, звёзды, награда, попап сундука ----
	await _test_campaign(PC_CTRL, "pc")
	# ---- 3. Песочница (ПК) ----
	await _test_sandbox(PC_CTRL, "pc")
	# ---- 4. Модификаторы (ПК) ----
	await _test_modifiers(PC_CTRL, "pc")
	# ---- 5. PvP-guard: в PvP экран не показывается ----
	await _test_pvp_guard(PC_CTRL, "pc")
	# ---- 6. Мобильный контроллер: кампания + песочница ----
	await _test_campaign(MOB_CTRL, "mobile")
	await _test_sandbox(MOB_CTRL, "mobile")

	if fails.is_empty():
		print("E2E_GAME_END_ALL_PASS")
		get_tree().quit(0)
	else:
		for f in fails:
			print("E2E_FAIL ", f)
		print("E2E_GAME_END_FAILED count=", fails.size())
		get_tree().quit(1)

func _check(cond: bool, name: String) -> void:
	if not cond:
		fails.append(name)

func _clear_ui() -> void:
	var ui := get_node("UI")
	for ch in ui.get_children():
		ch.free()
	get_tree().paused = false

func _modal_count() -> int:
	return get_node("UI").get_child_count()

func _test_campaign(ctrl_script: Script, tag: String) -> void:
	_clear_ui()
	GameSession.game_mode = GameConstants.GameMode.CAMPAIGN
	GameSession.current_level = 1
	GameSession.current_wave = 3
	GameSession.current_game_score = 1234
	GameSession.base_health = 10
	DataManager.ensure_campaign_capacity(4)
	DataManager.level_option[0] = false
	var money_before: int = DataManager.data_money

	var c = ctrl_script.new()
	add_child(c)
	c.initialize(self)
	c.end_game_company()

	_check(c.game_ended, tag + " campaign: game_ended")
	_check(c.stars_earned == 3, tag + " campaign: stars 3 (hp10)")
	_check(_modal_count() > 0, tag + " campaign: modal added")
	_check(DataManager.level_option[0] == true, tag + " campaign: first-clear persisted")
	_check(GameSession.current_game_score == 0, tag + " campaign: score reset")
	_check(DataManager.data_money > money_before, tag + " campaign: gold granted")
	_check(c.get_node("UI").get_child_count() > 0 if c.has_node("UI") else _modal_count() > 0, tag + " campaign: modal in UI")

	# Попап сундука (первое открытие даёт карты; при пустых картах — переход в меню,
	# его в тесте не вызываем).
	var svc = c._service
	var card_counts: Array = svc.resolve_card_counts()
	_check(svc.total_cards(card_counts) > 0, tag + " campaign: card rewards pending")
	if svc.total_cards(card_counts) > 0:
		c.open_chest_pressed()
		_check(_modal_count() > 0, tag + " campaign: chest popup added")
	# Оригинальная семантика: при попапе сундука пауза снимается самим попапом/переходом,
	# open_chest_pressed её не снимает — здесь только фиксируем, что не упали.

	_clear_ui()
	c.free()
	# небольшая пауза, чтобы отложенные колбэки (sync_profile) отработали
	await get_tree().process_frame
	get_tree().paused = false

func _test_sandbox(ctrl_script: Script, tag: String) -> void:
	_clear_ui()
	GameSession.game_mode = GameConstants.GameMode.SANDBOX
	GameSession.current_game_score = 200
	GameSession.current_wave = 5
	GameSession.base_health = 10

	var c = ctrl_script.new()
	add_child(c)
	c.initialize(self)
	c.end_game()

	_check(c.game_ended, tag + " sandbox: game_ended")
	_check(c.stars_earned == 1, tag + " sandbox: win -> 1 star")
	_check(_modal_count() > 0, tag + " sandbox: modal added")
	_check(GameSession.current_game_score == 0, tag + " sandbox: score reset")

	_clear_ui()
	c.free()
	await get_tree().process_frame
	get_tree().paused = false

func _test_modifiers(ctrl_script: Script, tag: String) -> void:
	_clear_ui()
	GameSession.game_mode = GameConstants.GameMode.RANDOM_MODIFIERS
	GameSession.current_game_score = 300
	GameSession.current_wave = 7
	GameSession.base_health = 10

	var c = ctrl_script.new()
	add_child(c)
	c.initialize(self)
	c.end_game_modifiers(true)

	_check(c.game_ended, tag + " modifiers: game_ended")
	_check(c.stars_earned == 1, tag + " modifiers: win -> 1 star")
	_check(_modal_count() > 0, tag + " modifiers: modal added")

	_clear_ui()
	c.free()
	await get_tree().process_frame
	get_tree().paused = false

func _test_pvp_guard(ctrl_script: Script, tag: String) -> void:
	_clear_ui()
	GameSession.game_mode = GameConstants.GameMode.PVP
	GameSession.current_game_score = 500

	var c = ctrl_script.new()
	add_child(c)
	c.initialize(self)
	c.end_game()
	_check(not c.game_ended, tag + " pvp: end_game ignored in pvp")
	_check(_modal_count() == 0, tag + " pvp: no modal")

	GameSession.game_mode = GameConstants.GameMode.SANDBOX
	_clear_ui()
	c.free()
	await get_tree().process_frame
