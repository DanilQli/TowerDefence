extends Node
var errors := 0
func check(ok: bool, label: String) -> void:
	if ok: print("PASS: ",label)
	else:
		errors += 1
		printerr("FAIL: ",label)
func _ready() -> void:
	await get_tree().create_timer(0.4).timeout
	AuthService.current_user = {"uid":"godot-owner", "is_registered":true}
	AuthService.is_authenticated = true
	AuthService.is_guest = false
	var fake := Node.new()
	fake.set_script(load("res://Tests/FakePromoAuth.gd"))
	fake.auth = {"localid":"godot-owner", "idtoken":"owner-token"}
	add_child(fake)
	AuthService._plugin_auth = fake
	var result: Dictionary = await preload("res://Systems/ServerExchange.gd").purchase(self,"ex_d2g_small")
	check(bool(result.get("ok",false)), "server exchange accepted")
	check(DataManager.data_money == 950 and DataManager.data_diamond == 70, "server-selected exchange values applied")
	check(bool(DataManager.data.get("ServerEconomyEnabled",false)), "server economy mode enabled for account")
	var second: Dictionary = await preload("res://Systems/ServerExchange.gd").purchase(self,"ex_d2t_small")
	check(bool(second.get("ok",false)), "token exchange accepted")
	check(DataManager.data_diamond == 25 and DataManager.data_token == 12, "token exchange applied")
	var rejected: Dictionary = await preload("res://Systems/ServerExchange.gd").purchase(self,"ex_d2g_small")
	check(not bool(rejected.get("ok",true)), "insufficient funds rejected")
	check(DataManager.data_money == 950 and DataManager.data_diamond == 25, "rejection preserves balance")
	AuthService._plugin_auth = null
	AuthService.is_authenticated = false
	fake.queue_free()
	await get_tree().process_frame
	print("EXCHANGE_END_TO_END_TESTS ","PASS" if errors == 0 else "FAIL")
	get_tree().quit(0 if errors == 0 else 1)
