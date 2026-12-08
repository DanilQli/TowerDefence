# Tests/PromoEndToEndTests.gd
## Промокод целиком через HTTP-запрос: сервер выдал награду — клиент её принял.
##
## Адрес сервера берётся из NetworkManager (PVP_SERVER), поэтому тест можно
## прогнать на локальной заглушке /tmp/promo_stub.py — она отдаёт такой же
## ответ, как боевой /api/promo/redeem для кода BUNNYHUG2027.
extends Node

const CODE := "BUNNYHUG2027"
const GOLD := 5000
const DIAMONDS := 999

var errors := 0


func check(ok: bool, label: String) -> void:
	if ok:
		print("PASS: ", label)
	else:
		errors += 1
		printerr("FAIL: ", label)


## Создаёт диалог, вводит код и ждёт, пока запрос закончится.
## Возвращает сам диалог (он может уже быть удалён после показа награды).
func _apply_code(host: Node) -> CanvasLayer:
	var dlg := CanvasLayer.new()
	dlg.set_script(load("res://Systems/PromoCodeDialog.gd"))
	host.add_child(dlg)
	await get_tree().process_frame
	(dlg.get("_input") as LineEdit).text = CODE
	dlg.call("_on_apply")
	for i in 400:
		if not is_instance_valid(dlg):
			break
		if not bool(dlg.get("_busy")):
			break
		await get_tree().process_frame
	return dlg


func _ready() -> void:
	# Изоляция от прошлых прогонов: иначе сохранённая ревизия экономики выше
	# серверной заставит клиент правильно проигнорировать кошелёк — и тест
	# падал бы на грязном профиле, а не из-за кода.
	DataManager.data.erase("ServerEconomyRevision")
	DataManager.data_money = 0
	DataManager.data_diamond = 0
	DataManager.ensure_spell_entry("spell_1")
	DataManager.ensure_spell_entry("spell_25")
	var tower_before: int = int(DataManager.tower_data["Turret_1T1"]["cards"])
	var last_tower_before: int = int(DataManager.tower_data["Turret_20T1"]["cards"])
	var spell_before: int = int(DataManager.spell_data["spell_1"].get("cards", 0))
	var last_spell_before: int = int(DataManager.spell_data["spell_25"].get("cards", 0))

	# Пустая сессия Firebase должна успеть завершиться до подстановки токена.
	await get_tree().create_timer(0.4).timeout
	AuthService.current_user = {"uid": "godot-promo", "is_registered": true}
	AuthService.is_authenticated = true
	AuthService.is_guest = false
	var fake := Node.new()
	fake.set_script(load("res://Tests/FakePromoAuth.gd"))
	fake.auth = {"localid": "godot-promo", "idtoken": "promo-token"}
	add_child(fake)
	AuthService._plugin_auth = fake

	var dlg: CanvasLayer = await _apply_code(self)
	check(not is_instance_valid(dlg) or not bool(dlg.get("_busy")), "HTTP request completed")
	check(DataManager.data_money == GOLD and DataManager.data_diamond == DIAMONDS,
		"HTTP redemption awards exact balance: %d / %d" % [DataManager.data_money, DataManager.data_diamond])
	check(preload("res://Systems/SkinService.gd").is_owned("Turret_2T1", "promo_star_bunny"),
		"HTTP redemption grants exclusive skin")

	# Карты из ответа сервера должны лечь в данные игрока, а не остаться строкой.
	var tower_after: int = int(DataManager.tower_data["Turret_1T1"]["cards"])
	var last_tower_after: int = int(DataManager.tower_data["Turret_20T1"]["cards"])
	var spell_after: int = int(DataManager.spell_data["spell_1"].get("cards", 0))
	var last_spell_after: int = int(DataManager.spell_data["spell_25"].get("cards", 0))
	check(tower_after == tower_before + 20 and last_tower_after == last_tower_before + 20,
		"tower cards applied (+20 у первой и последней): %d / %d" % [tower_after, last_tower_after])
	check(spell_after == spell_before + 20 and last_spell_after == last_spell_before + 20,
		"spell cards applied (+20 у первого и последнего): %d / %d" % [spell_after, last_spell_after])
	check(DataManager.tower_data["Turret_10T1"]["cards"] >= 20, "карты есть и у средней башни")
	check(DataManager.spell_data["spell_13"]["cards"] >= 20, "карты есть и у среднего заклинания")

	# После успешной активации диалог закрывается, а награду показывает лента
	# иконок RewardReveal (а не строки текста, как раньше).
	var reveal_found := false
	for node in get_tree().root.get_children():
		if node is CanvasLayer and node.get_script() != null and str(node.get_script().resource_path).ends_with("RewardReveal.gd"):
			reveal_found = true
			break
	check(reveal_found, "награда показана лентой иконок RewardReveal")

	# Повторная активация: сервер возвращает тот же чек, двойного начисления нет.
	DataManager.data["ServerEconomyRevision"] = 1
	var dlg2: CanvasLayer = await _apply_code(self)
	check(not is_instance_valid(dlg2) or not bool(dlg2.get("_busy")), "retry request completed")
	check(DataManager.data_money == GOLD and DataManager.data_diamond == DIAMONDS,
		"retry returns receipt without double reward")
	check(int(DataManager.tower_data["Turret_1T1"]["cards"]) == tower_after,
		"retry does not duplicate cards")

	AuthService._plugin_auth = null
	AuthService.is_authenticated = false
	fake.queue_free()
	if is_instance_valid(dlg):
		dlg.queue_free()
	if is_instance_valid(dlg2):
		dlg2.queue_free()
	await get_tree().process_frame
	print("PROMO_END_TO_END_TESTS ", "PASS" if errors == 0 else "FAIL")
	get_tree().quit(0 if errors == 0 else 1)
