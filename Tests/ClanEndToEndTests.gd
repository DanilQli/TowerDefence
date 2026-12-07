extends Node
var errors := 0
func check(ok: bool, label: String) -> void:
	if ok: print("PASS: ",label)
	else:
		errors += 1
		printerr("FAIL: ",label)
func _ready() -> void:
	# Let the normal empty Firebase session finish before injecting test auth.
	await get_tree().create_timer(0.4).timeout
	AuthService.current_user = {"uid":"godot-member", "is_registered":true}
	AuthService.is_authenticated = true
	AuthService.is_guest = false
	var fake := Node.new()
	fake.set_script(load("res://Tests/FakePromoAuth.gd"))
	fake.auth = {"localid":"godot-member", "idtoken":"member-token"}
	add_child(fake)
	AuthService._plugin_auth = fake
	var dialog := CanvasLayer.new()
	dialog.set_script(load("res://Systems/ClanDialog.gd"))
	add_child(dialog)
	for i in 500:
		if not dialog._my_data.is_empty(): break
		await get_tree().process_frame
	check(not dialog._my_data.is_empty(), "authenticated GET loaded clan")
	check(dialog._economy_available, "server advertises experimental economy")
	var requests: Array = dialog._my_data.get("requests", [])
	check(requests.size() == 1, "clan card request visible")
	if requests.size() == 1:
		var rid: int = int(requests[0].id)
		dialog._post_action("/api/clan/cards/donate", {"request_id":rid})
		for i in 500:
			if DataManager.tower_data["Turret_1T1"].get("cards", -1) == 2: break
			await get_tree().process_frame
		check(DataManager.tower_data["Turret_1T1"]["cards"] == 2, "donor inventory decremented from server snapshot")
		for i in 500:
			if not dialog._my_data.get("requests", []).is_empty() and int(dialog._my_data.requests[0].got) == 1: break
			await get_tree().process_frame
		check(int(dialog._my_data.requests[0].got) == 1, "request counter updated after transfer")
	# Switch accounts and verify the recipient gets the transferred card on GET.
	dialog.queue_free()
	await get_tree().process_frame
	AuthService.current_user = {"uid":"godot-owner", "is_registered":true}
	fake.auth = {"localid":"godot-owner", "idtoken":"owner-token"}
	var owner_dialog := CanvasLayer.new()
	owner_dialog.set_script(load("res://Systems/ClanDialog.gd"))
	add_child(owner_dialog)
	for i in 500:
		if not owner_dialog._my_data.is_empty(): break
		await get_tree().process_frame
	check(not owner_dialog._my_data.is_empty(), "recipient clan loaded")
	check(DataManager.tower_data["Turret_1T1"]["cards"] == 1, "recipient inventory synced from server")
	owner_dialog.queue_free()
	AuthService._plugin_auth = null
	AuthService.is_authenticated = false
	fake.queue_free()
	await get_tree().process_frame
	print("CLAN_END_TO_END_TESTS ","PASS" if errors == 0 else "FAIL")
	get_tree().quit(0 if errors == 0 else 1)
