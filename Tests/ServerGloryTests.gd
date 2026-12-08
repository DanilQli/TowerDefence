## Путь славы, VIP и сундуки как серверные данные.
##
## Что проверяем (это ровно замечание «сервер должен знать и валидировать»):
##  1) ответ сервера (уровень, прогресс, VIP, список забранных наград)
##     применяется к локальному состоянию целиком, включая отметки о наградах;
##  2) испорченный или подделанный ответ не портит сейв;
##  3) отметки о забранном строятся из (этап, дорожка) и не выходят за границы
##     таблицы наград;
##  4) перенос старого прогресса не отправляет серверу невозможную пару
##     «уровень/прогресс»;
##  5) op_id годится для серверной идемпотентности.
extends Node

var errors: int = 0


func check(ok: bool, msg: String) -> void:
	if ok:
		print("PASS: ", msg)
	else:
		errors += 1
		printerr("FAIL: ", msg)


func _ready() -> void:
	await get_tree().process_frame
	TranslationServer.set_locale("ru")
	_test_apply_server_state()
	_test_reject_garbage()
	_test_claims_bounds()
	_test_migration_progress()
	_test_op_id()
	_test_error_texts()
	if errors == 0:
		print("SERVER_GLORY_TESTS PASS")
	else:
		print("SERVER_GLORY_TESTS FAIL (%d)" % errors)
	get_tree().quit(0 if errors == 0 else 1)


## Сервер говорит: 5-й уровень, 12 прогресса, VIP, забраны этапы 1..3 (обычная)
## и этап 2 (VIP). Локальное состояние должно совпасть, а не «дополнить» его.
func _test_apply_server_state() -> void:
	print("[apply_server_state]")
	DataManager.glory_level = 0
	DataManager.glory_progress = 0
	DataManager.glory_vip = false
	DataManager.glory_rewards_level_get = []
	var claims: Array = [[1, 0], [2, 0], [2, 1], [3, 0]]
	var ok := ServerGlory.apply_glory({"level": 5, "progress": 12, "xp": 400, "vip": true}, claims)
	check(ok, "серверное состояние применено")
	check(DataManager.glory_level == 5, "уровень взят с сервера (5)")
	check(DataManager.glory_progress == 12, "прогресс взят с сервера (12)")
	check(DataManager.glory_vip == true, "VIP взят с сервера")
	check(DataManager.glory_rewards_level_get.size() == 50, "отметок ровно 50 этапов")
	check(int(DataManager.glory_rewards_level_get[0][0]) == 1, "этап 1 обычная — забрана")
	check(int(DataManager.glory_rewards_level_get[1][1]) == 1, "этап 2 VIP — забрана")
	check(int(DataManager.glory_rewards_level_get[2][0]) == 1, "этап 3 обычная — забрана")
	check(int(DataManager.glory_rewards_level_get[0][1]) == 0, "этап 1 VIP — не забрана")
	check(int(DataManager.glory_rewards_level_get[4][0]) == 0, "этап 5 не забран")
	# Сохранено и в сейв, а не только в памяти.
	var saved: Dictionary = DataManager.data.get("PathOfGlory", {})
	check(int(saved.get("level", -1)) == 5, "уровень записан в PathOfGlory")
	check(bool(saved.get("vip", false)) == true, "VIP записан в PathOfGlory")


## Подделка: строка вместо числа, отрицательный уровень, «да» вместо bool.
func _test_reject_garbage() -> void:
	print("[reject_garbage]")
	DataManager.glory_level = 2
	DataManager.glory_progress = 3
	DataManager.glory_vip = false
	check(not ServerGlory.apply_glory({"level": "50", "progress": 0, "vip": true}, []), "строка вместо уровня отклонена")
	check(DataManager.glory_level == 2, "уровень не изменился после подделки")
	check(not ServerGlory.apply_glory(null, []), "пустой ответ отклонён")
	check(not ServerGlory.apply_glory({"progress": 5}, []), "ответ без уровня отклонён")
	# Отрицательный прогресс не должен уйти в сейв.
	check(ServerGlory.apply_glory({"level": 1, "progress": -40, "vip": false}, []), "отрицательный прогресс обрезан, а не отклонён")
	check(DataManager.glory_progress == 0, "прогресс не бывает отрицательным")


## Список забранного может прийти любым: за границами таблицы его игнорируем.
func _test_claims_bounds() -> void:
	print("[claims_bounds]")
	var ok := ServerGlory.apply_glory({"level": 50, "progress": 0, "vip": false},
		[[0, 0], [51, 0], [50, 2], [-1, 0], [3, -1], ["4", "0"], [7, 1], [50, 0]])
	check(ok, "состояние с мусором в отметках применено")
	check(int(DataManager.glory_rewards_level_get[49][0]) == 1, "этап 50 обычная — забрана")
	check(int(DataManager.glory_rewards_level_get[49].size()) == 2, "мусорная дорожка не добавила третий слот")
	check(int(DataManager.glory_rewards_level_get[6][1]) == 1, "этап 7 VIP — забрана")
	check(int(DataManager.glory_rewards_level_get[3][0]) == 1, "этап 4 обычная (строка \"4\") — забрана")
	check(DataManager.glory_rewards_level_get.size() == 50, "мусор не растянул таблицу")
	check(int(DataManager.glory_level) == 50, "уровень 50 допустим")


## Миграция: прогресс не может превышать порог своего уровня.
func _test_migration_progress() -> void:
	print("[migration_progress]")
	var threshold: int = int(GameConstants.NUMBER_EXPERIENCE_GLORY[2])
	check(ServerGlory.clamp_migration_progress(2, threshold - 1) == threshold - 1, "нормальный прогресс сохраняется")
	check(ServerGlory.clamp_migration_progress(2, threshold) == 0, "прогресс на пороге обнуляется")
	check(ServerGlory.clamp_migration_progress(2, 100000) == 0, "огромный прогресс обнуляется")
	check(ServerGlory.clamp_migration_progress(-5, 7) == 7, "отрицательный уровень → 0")
	check(ServerGlory.clamp_migration_progress(50, 7) == 0, "на максимальном уровне прогресса нет")


## op_id: 16..80 символов [A-Za-z0-9_-], иначе сервер отклонит операцию.
func _test_op_id() -> void:
	print("[op_id]")
	var pattern := RegEx.new()
	pattern.compile("^[A-Za-z0-9_-]{16,80}$")
	var bad := 0
	for i in range(200):
		var op := ServerGlory.new_op_id("gloryclaim")
		if pattern.search(op) == null:
			bad += 1
	check(bad == 0, "все op_id проходят серверный формат")
	check(ServerGlory.new_op_id("a") != ServerGlory.new_op_id("a"), "op_id не повторяются")


func _test_error_texts() -> void:
	print("[error_texts]")
	for code in ["already_claimed", "stage_locked", "vip_required", "not_enough_diamonds", "vip_already_bought"]:
		var text := ServerGlory.error_text(code)
		check(not text.is_empty() and not text.begins_with("KEY_"), "есть текст для ошибки %s" % code)
