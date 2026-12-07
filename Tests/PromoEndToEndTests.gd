extends Node
var errors := 0
func check(ok: bool, label: String) -> void:
	if ok: print("PASS: ", label)
	else:
		errors += 1
		printerr("FAIL: ", label)
func _ready() -> void:
	# Let the normal empty Firebase session finish before injecting test auth.
	await get_tree().create_timer(0.4).timeout
	AuthService.current_user = {"uid":"godot-promo", "is_registered":true}
	AuthService.is_authenticated = true
	AuthService.is_guest = false
	var fake := Node.new()
	fake.set_script(load("res://Tests/FakePromoAuth.gd"))
	# localid must match the signed-in test user or AuthService refuses the token.
	fake.auth = {"localid":"godot-promo", "idtoken":"promo-token"}
	add_child(fake)
	AuthService._plugin_auth = fake
	var dlg := CanvasLayer.new()
	dlg.set_script(load("res://Systems/PromoCodeDialog.gd"))
	add_child(dlg)
	await get_tree().process_frame
	(dlg.get("_input") as LineEdit).text = "BUNNYHUG2027"
	dlg._on_apply()
	for i in 240:
		if not dlg._busy: break
		await get_tree().process_frame
	check(not dlg._busy, "HTTP request completed")
	check(DataManager.data_money == 500 and DataManager.data_diamond == 20, "HTTP redemption awards exact balance")
	check(preload("res://Systems/SkinService.gd").is_owned("Turret_2T1","promo_star_bunny"), "HTTP redemption grants exclusive skin")
	check((dlg.get("_status_lbl") as Label).text.contains("✅"), "dialog shows success")
	dlg._on_apply()
	for i in 240:
		if not dlg._busy: break
		await get_tree().process_frame
	check(not dlg._busy and DataManager.data_money == 500 and DataManager.data_diamond == 20, "retry returns receipt without double reward")
	AuthService._plugin_auth = null
	AuthService.is_authenticated = false
	dlg.queue_free()
	fake.queue_free()
	await get_tree().process_frame
	print("PROMO_END_TO_END_TESTS ", "PASS" if errors == 0 else "FAIL")
	get_tree().quit(0 if errors == 0 else 1)
