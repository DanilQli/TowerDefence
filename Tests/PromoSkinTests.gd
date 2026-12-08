extends Node
const CATALOG = preload("res://Systems/SkinCatalog.gd")
const SERVICE = preload("res://Systems/SkinService.gd")
const PREVIEW = preload("res://Systems/SkinPreview.gd")
var errors := 0
func check(ok: bool, msg: String) -> void:
	if ok: print("PASS: ", msg)
	else:
		errors += 1
		printerr("FAIL: ", msg)
func _ready() -> void:
	var tid := "Turret_2T1"
	var sid := "promo_star_bunny"
	var entry: Dictionary = CATALOG.get_skin(tid, sid)
	check(entry.get("kind", "") == "promo" and int(entry.get("price", -1)) == 0, "exclusive catalog entry")
	check(entry.get("art", []).size() == 8, "eight stage textures")
	for i in range(10):
		check(PREVIEW.for_skin(2, sid, i) != null, "level preview " + str(i))
	check(not SERVICE.is_owned(tid, sid), "new account does not own promo skin")
	check(SERVICE.purchase(tid, sid) == "KEY_SKIN_UNKNOWN", "promo skin cannot be purchased")
	for path in ["res://Scenes/SupportScenes/shop_skins_tab.gd", "res://Scenes/Mobile/shop_skins_tab_mobile.gd"]:
		var tab := Control.new()
		tab.set_script(load(path))
		add_child(tab)
		await get_tree().process_frame
		tab.tower_picker.select(1)
		tab._on_tower_selected(1)
		var before: int = tab.cards.get_child_count()
		check(SERVICE.grant_promo_skin(tid, sid), "grant saved: " + path)
		tab._refresh()
		check(tab.cards.get_child_count() == before + 1, "skin appears only when owned: " + path)
		check(SERVICE.select_skin(tid, sid) == "KEY_SKIN_SAVED", "owned skin equip: " + path)
		check(SERVICE.selected(tid) == sid, "skin is equipped: " + path)
		# Restore unowned state before testing the other UI.
		DataManager.data["Skins"]["owned"][tid].erase(sid)
		DataManager.data["Skins"]["selected"][tid] = "default"
		DataManager.write_file()
		tab.queue_free()
		await get_tree().process_frame
	# Снимок кошелька управляет только промо-скинами: купленный за алмазы скин
	# не должен исчезать при синхронизации (в т.ч. при пустом списке скинов).
	var economy = load("res://Systems/ServerEconomy.gd")
	DataManager.data["Skins"] = {"owned": {}, "selected": {}}
	check(SERVICE.grant_promo_skin(tid, sid), "prefill promo skin")
	DataManager.data["Skins"]["owned"]["Turret_2T1"].append("skin_01")
	DataManager.write_file()
	check(economy.apply_reward_snapshot({"gold": 300, "diamonds": 30, "skins": ["skin:Turret_2T1:promo_star_bunny"]}), "snapshot with promo skin")
	check(SERVICE.is_owned(tid, sid) and SERVICE.is_owned(tid, "skin_01"), "both skins kept")
	check(economy.apply_reward_snapshot({"gold": 300, "diamonds": 30, "skins": []}), "snapshot without promo skin")
	check(not SERVICE.is_owned(tid, sid), "promo skin revoked by snapshot")
	check(SERVICE.is_owned(tid, "skin_01"), "bought skin survives snapshot")
	print("PROMO_SKIN_TESTS ", "PASS" if errors == 0 else "FAIL")
	get_tree().quit(0 if errors == 0 else 1)
