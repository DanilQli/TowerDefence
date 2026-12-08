extends Node
var errors := 0
func check(ok: bool, label: String) -> void:
	if ok: print("PASS: ", label)
	else:
		errors += 1
		printerr("FAIL: ", label)
func _ready() -> void:
	await get_tree().create_timer(0.4).timeout
	AuthService.current_user = {"uid":"godot-buyer", "is_registered":true}
	AuthService.is_authenticated = true
	AuthService.is_guest = false
	var fake := Node.new()
	fake.set_script(load("res://Tests/FakePromoAuth.gd"))
	fake.auth = {"localid":"godot-buyer", "idtoken":"buyer-token"}
	add_child(fake)
	AuthService._plugin_auth = fake
	DataManager.data["ServerEconomyEnabled"] = true
	# The account starts with 500 gold and holds the four starter guns. Turret_2T1
	# is a rare starter: owned, so buying it again is an upgrade that needs cards.
	# The wallet rolls over between runs, so read it instead of assuming a fresh
	# account: an empty wallet is refilled by the fixture on the stub side.
	var before: int = DataManager.data_money
	print("DEBUG wallet at start: ", before)
	var owned: Dictionary = await preload("res://Systems/ServerTowerPurchase.gd").purchase(self, "Turret_2T1")
	print("DEBUG owned: ", owned)
	check(not bool(owned.get("ok", true)) and str(owned.get("reason", "")) in ["not_enough_cards", "not_enough_gold"], "the starter gun is owned, so its second step needs gold and cards")
	# The fixture account does not own Turret_5T1 (a common tower), so the server
	# must quote a 250-gold unlock rather than an upgrade step.
	var tower: Dictionary = await preload("res://Systems/ServerTowerPurchase.gd").purchase(self, "Turret_5T1")
	print("DEBUG tower: ", tower)
	check(bool(tower.get("ok", false)), "server sold the 250-gold tower")
	check(str(tower.get("action", "")) == "unlock" and int(tower.get("gold_cost", 0)) == 250, "server chose the unlock price and action")
	# A 600-gold rare now costs more than the 250 gold left on the wallet.
	var pricy: Dictionary = await preload("res://Systems/ServerTowerPurchase.gd").purchase(self, "Turret_7T1")
	print("DEBUG pricy: ", pricy)
	check(not bool(pricy.get("ok", true)) and str(pricy.get("reason", "")) == "not_enough_gold", "server refused the 600-gold unlock on a 250-gold wallet")
	# Each card unlock bumps the account's critical damage; the exact number
	# depends on how many unlocks this fixture account has done before.
	check(int(tower.get("wallet", {}).get("critical_damage", 0)) > 100 and DataManager.critical_damage == int(tower.get("wallet", {}).get("critical_damage", 0)), "server card purchase grants critical damage")
	check(bool(DataManager.tower_data["Turret_5T1"].get("have", false)), "snapshot unlocked the tower locally")
	check(DataManager.data_money == before - 250, "server balance applied after the purchase")
	check(DataManager.data_money == 250, "the rare unlock cost the server's 250 gold")
	var upgrade: Dictionary = await preload("res://Systems/ServerTowerPurchase.gd").purchase(self, "Turret_5T1")
	print("DEBUG upgrade: ", upgrade)
	check(not bool(upgrade.get("ok", true)) and str(upgrade.get("reason", "")) in ["not_enough_cards", "not_enough_gold"], "upgrade asks the server for gold and cards")
	var locked: Dictionary = await preload("res://Systems/ServerTowerPurchase.gd").purchase(self, "Turret_not_a_card")
	check(not bool(locked.get("ok", true)) and str(locked.get("reason", "")) == "invalid_card", "unknown card rejected by the server")
	check(DataManager.data_money == 250, "refused purchases did not change the balance")
	var battle = preload("res://Systems/ServerBattle.gd")
	check(battle.is_enabled(), "battle verification active for server account")
	var started: bool = await battle.start(self, 1)
	print("DEBUG start: ", started)
	check(started, "battle start accepted")
	# Wait past the server's minimum battle duration before reporting a result.
	await get_tree().create_timer(21.0).timeout
	# The server checks plausibility against its own wave table, so a wave count
	# past the end of the level is refused outright.
	var fake_result: Dictionary = await battle.finish(self, 1, 3, 900, 31)
	print("DEBUG fake: ", fake_result)
	check(not bool(fake_result.get("ok", true)) and str(fake_result.get("reason", "")) == "implausible_waves", "implausible wave count rejected")
	AuthService._plugin_auth = null
	AuthService.is_authenticated = false
	fake.queue_free()
	print("SERVER_TOWER_AND_BATTLE_TESTS ", "PASS" if errors == 0 else "FAIL")
	get_tree().quit(0 if errors == 0 else 1)
