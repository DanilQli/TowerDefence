# Tests/PromoWalletTests.gd
## Снимок кошелька ровно в том виде, в каком его присылает боевой сервер
## (с картами заклинаний spell_N и скином), должен применяться без отказа.
## Раньше валидация знала только Turret_NT1 и один скин — игрок получал
## «Не удалось сохранить награду».
extends Node

const SKINS = preload("res://Systems/SkinService.gd")
var errors: int = 0


func check(ok: bool, msg: String) -> void:
	if ok:
		print("PASS: ", msg)
	else:
		errors += 1
		printerr("FAIL: ", msg)


func _ready() -> void:
	await get_tree().process_frame
	var raw: String = FileAccess.get_file_as_string("res://Tests/fixtures/wallet_spells.json")
	check(not raw.is_empty(), "fixture с боевым кошельком читается")
	var wallet: Variant = JSON.parse_string(raw)
	check(wallet is Dictionary, "кошелёк разобран как словарь")
	if not wallet is Dictionary:
		get_tree().quit(1)
		return

	# 1. Применение боевого снимка (карты заклинаний + скин + деньги).
	var applied: bool = preload("res://Systems/ServerEconomy.gd").apply_reward_snapshot(wallet)
	check(applied, "боевой снимок применяется, а не отбивается валидацией")
	check(DataManager.data_money == int(wallet["gold"]), "золото из снимка записалось")
	check(DataManager.data_diamond == int(wallet["diamonds"]), "алмазы из снимка записались")
	check(SKINS.is_owned("Turret_2T1", "promo_star_bunny"), "скин из снимка выдан")
	check(DataManager.data["Skins"]["owned"]["Turret_2T1"].count("promo_star_bunny") == 1,
		"скин не дублируется")

	# 2. Мусор по-прежнему отбивается.
	var junk: Dictionary = wallet.duplicate(true)
	junk["cards"]["hacker_card"] = {"amount": 5, "unlocked": true}
	check(not preload("res://Systems/ServerEconomy.gd").apply_reward_snapshot(junk),
		"неизвестная карта в снимке отклоняется")
	var junk_skin: Dictionary = wallet.duplicate(true)
	junk_skin["skins"] = ["skin:Turret_99T1:nonexistent"]
	check(not preload("res://Systems/ServerEconomy.gd").apply_reward_snapshot(junk_skin),
		"несуществующий скин в снимке отклоняется")

	# 3. Карты заклинаний раскладываются диалогом промокода.
	# В снимке кошелька карта — словарь {amount, unlocked, level}, а чек
	# промокода присылает другое: {"spell_1": 20}. Приводим к форме чека.
	var receipt_cards: Dictionary = {}
	for card_key in wallet["cards"].keys():
		var item: Variant = wallet["cards"][card_key]
		if item is Dictionary:
			receipt_cards[str(card_key)] = int(item.get("amount", 0))
		else:
			receipt_cards[str(card_key)] = int(item)
	var dialog: CanvasLayer = load("res://Systems/PromoCodeDialog.gd").new()
	add_child(dialog)
	await get_tree().process_frame
	var res: Dictionary = dialog.call("_apply_cards", receipt_cards)
	await get_tree().process_frame
	check(int(res.get("spell_total", 0)) > 0, "карты заклинаний из промокода раскладываются (%d)" % int(res.get("spell_total", 0)))
	check(int(res.get("tower_total", 0)) > 0, "карты башен из промокода раскладываются (%d)" % int(res.get("tower_total", 0)))
	check(int(res.get("unknown", 0)) == 0, "неизвестных карт в боевом снимке нет")

	# 4. Повторная активация (сервер уже отдал чек) не удваивает карты,
	# но и не теряет их: первый раз раскладывает, второй — нет.
	var spells_before: int = int(SpellCatalog.get_spell_cards("spell_1"))
	DataManager.data.erase("PromoCardsApplied")
	dialog.call("_show_reward", {"code": "BUNNYHUG2027", "gold": 5000, "diamonds": 999,
		"skins": ["skin:Turret_2T1:promo_star_bunny"], "cards": {"spell_1": 20, "Turret_1T1": 20},
		"already_redeemed": true})
	await get_tree().process_frame
	var after_first: int = int(SpellCatalog.get_spell_cards("spell_1"))
	check(after_first > spells_before, "повторная активация добирает недополученные карты (%d → %d)" % [spells_before, after_first])
	var dialog2: CanvasLayer = load("res://Systems/PromoCodeDialog.gd").new()
	add_child(dialog2)
	await get_tree().process_frame
	dialog2.call("_show_reward", {"code": "BUNNYHUG2027", "gold": 5000, "diamonds": 999,
		"skins": [], "cards": {"spell_1": 20, "Turret_1T1": 20}, "already_redeemed": true})
	await get_tree().process_frame
	check(int(SpellCatalog.get_spell_cards("spell_1")) == after_first, "третья попытка карты не дублирует")

	if errors == 0:
		print("PROMO_WALLET_TESTS PASS")
	else:
		print("PROMO_WALLET_TESTS FAIL (%d)" % errors)
	get_tree().quit(0 if errors == 0 else 1)
