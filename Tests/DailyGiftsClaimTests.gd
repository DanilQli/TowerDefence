# Tests/DailyGiftsClaimTests.gd
## Реальный экран ежедневных подарков: открываем настоящую сцену и жмём
## «Получить». Проверяем, что награда выдаётся, а не падает с
## «Function "claim_today()" is a coroutine, so it must be called with await».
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
	# Тест обязан быть герметичным: если запускать его на реальном аккаунте,
	# где подарок уже получен сегодня, проверка «подарок доступен» падала не
	# из-за кода, а из-за состояния сейва. Поэтому чистим только блок подарков.
	if DataManager.data is Dictionary:
		DataManager.data.erase("DailyGifts")
		DataManager.write_file()
	await get_tree().process_frame
	var st: Dictionary = DailyGiftsManager.get_status()
	check(bool(st.get("can_claim", false)), "подарок сегодня доступен")
	var coins_before: int = int(DataManager.data_money)

	var scene: PackedScene = load("res://Scenes/SupportScenes/daily_gifts.tscn")
	check(scene != null, "сцена ежедневных подарков существует")
	var screen: Node = scene.instantiate()
	add_child(screen)
	await get_tree().process_frame
	await get_tree().process_frame
	check(screen.has_method("_on_claim_pressed"), "кнопка получения на месте")

	screen.call("_on_claim_pressed")
	# Корутина доходит до конца за несколько кадров.
	for i in 240:
		await get_tree().process_frame
		if int(DataManager.data_money) != coins_before:
			break
	await get_tree().create_timer(0.3).timeout

	var claimed: int = int(DailyGiftsManager.get_status().get("claimed_count", 0))
	check(claimed >= 1, "день отмечен полученным (claimed_count=%d)" % claimed)
	check(int(DataManager.data_money) >= coins_before, "монеты не уменьшились (%d → %d)" % [coins_before, int(DataManager.data_money)])
	var again: Dictionary = await DailyGiftsManager.claim_today()
	check(not bool(again.get("ok", true)), "второй раз сегодня не выдаётся (%s)" % str(again.get("reason", "")))

	if errors == 0:
		print("DAILY_GIFTS_CLAIM_TESTS PASS")
	else:
		print("DAILY_GIFTS_CLAIM_TESTS FAIL (%d)" % errors)
	get_tree().quit(0 if errors == 0 else 1)
