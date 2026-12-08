extends Node
const SERVICE = preload("res://Systems/ServerEconomy.gd")
const SKINS = preload("res://Systems/SkinService.gd")
const SpellCatalog = preload("res://Systems/SpellCatalog.gd")
var errors := 0
func check(ok: bool, label: String) -> void:
	if ok: print("PASS: ", label)
	else:
		errors += 1
		printerr("FAIL: ", label)
func _ready() -> void:
	# The save file persists between runs; start with no stored revision so the
	# ordering checks below are deterministic.
	DataManager.data.erase("ServerEconomyRevision")
	var skin_id := "skin:Turret_2T1:promo_star_bunny"
	var snapshot := {"gold": 500, "diamonds": 20, "skins": [skin_id]}
	check(SERVICE.apply_reward_snapshot(snapshot), "apply server wallet and entitlement")
	check(DataManager.data_money == 500 and DataManager.data_diamond == 20, "balances match snapshot")
	check(SKINS.is_owned("Turret_2T1", "promo_star_bunny"), "exclusive skin granted")
	check(SERVICE.apply_reward_snapshot(snapshot), "retry snapshot")
	check(DataManager.data_money == 500 and DataManager.data_diamond == 20, "retry does not double currency")
	check(DataManager.data["Skins"]["owned"]["Turret_2T1"].count("promo_star_bunny") == 1, "retry does not duplicate skin")
	check(not SERVICE.apply_reward_snapshot({"gold":-1,"diamonds":20,"skins":[]}), "reject negative wallet")
	check(not SERVICE.apply_reward_snapshot({"gold":20,"diamonds":20,"skins":["invalid"]}), "reject unknown server skin")
	check(DataManager.data_money == 500 and SKINS.is_owned("Turret_2T1", "promo_star_bunny"), "invalid snapshot has no side effects")
	check(SERVICE.apply_reward_snapshot({"gold":17,"diamonds":5,"skins":[]}), "apply spent balance and no entitlement")
	check(DataManager.data_money == 17 and DataManager.data_diamond == 5, "server balance wins even if lower")
	check(not SKINS.is_owned("Turret_2T1", "promo_star_bunny"), "remove unverified local entitlement")
	check(SERVICE.apply_reward_snapshot({"gold":90,"diamonds":9,"skins":[],"revision":7,"tokens":0}), "apply revision seven")
	DataManager.data.erase("ServerEconomyEnabled")
	check(SERVICE.apply_reward_snapshot({"gold":800,"diamonds":80,"skins":[skin_id],"revision":6,"tokens":0}), "ignore older response")
	check(DataManager.data_money == 90 and DataManager.data_diamond == 9 and not SKINS.is_owned("Turret_2T1", "promo_star_bunny"), "older response cannot roll back state")
	var tower_snapshot := {"gold": 1300, "diamonds": 9, "skins": [], "revision": 8, "critical_damage": 104, "cards": {"Turret_2T1": {"unlocked": true, "amount": 2, "level": 3}}}
	check(SERVICE.apply_reward_snapshot(tower_snapshot), "apply tower levels from server")
	check(int(DataManager.tower_data["Turret_2T1"].get("level", -1)) == 3 and int(DataManager.tower_data["Turret_2T1"].get("cards", -1)) == 2, "server tower level and cards applied")
	check(DataManager.critical_damage == 104 and int(DataManager.data["Resources"]["critical_damage"]) == 104, "server critical damage applied")
	check(not SERVICE.apply_reward_snapshot({"gold": 1300, "diamonds": 9, "skins": [], "revision": 9, "cards": {"Turret_2T1": {"unlocked": true, "amount": 2, "level": 12}}}), "reject tower level above maximum")
	check(int(DataManager.tower_data["Turret_2T1"].get("level", -1)) == 3, "invalid tower snapshot has no side effects")
	# Reward cards the server banks must reach the real collection exactly once.
	for tower_key in DataManager.tower_data.keys():
		DataManager.tower_data[tower_key]["cards"] = 0
	DataManager.data.erase("ServerCardBankApplied")
	var bank_snapshot := {"gold": 1300, "diamonds": 9, "skins": [], "revision": 10, "tokens": 0, "card_bank": {"common": 7, "rare": 3}}
	check(SERVICE.apply_reward_snapshot(bank_snapshot), "apply reward card bank")
	# Сундук может выдать карту заклинания вместо башни, поэтому считаем
	# и карты башен, и карты заклинаний той же редкости.
	var common_total := 0
	for tower_key in DataManager.tower_data.keys():
		var tidx: int = int(str(tower_key).get_slice("_", 1).get_slice("T", 0)) - 1
		if tidx >= 0 and tidx < GameConstants.DATA_TOWER.size() and int(GameConstants.DATA_TOWER[tidx].type) == GameConstants.Rarity.COMMON:
			common_total += int(DataManager.tower_data[tower_key].get("cards", 0))
	for spell_key in DataManager.spell_data.keys():
		if int(SpellCatalog.SPELLS.get(spell_key, {}).get("rarity", -1)) == GameConstants.Rarity.COMMON:
			common_total += int(DataManager.spell_data[spell_key].get("cards", 0))
	check(common_total >= 7, "banked common cards distributed (%d)" % common_total)
	var common_after := common_total
	check(SERVICE.apply_reward_snapshot(bank_snapshot), "reapply bank snapshot")
	var common_again := 0
	for tower_key in DataManager.tower_data.keys():
		var tidx2: int = int(str(tower_key).get_slice("_", 1).get_slice("T", 0)) - 1
		if tidx2 >= 0 and tidx2 < GameConstants.DATA_TOWER.size() and int(GameConstants.DATA_TOWER[tidx2].type) == GameConstants.Rarity.COMMON:
			common_again += int(DataManager.tower_data[tower_key].get("cards", 0))
	for spell_key in DataManager.spell_data.keys():
		if int(SpellCatalog.SPELLS.get(spell_key, {}).get("rarity", -1)) == GameConstants.Rarity.COMMON:
			common_again += int(DataManager.spell_data[spell_key].get("cards", 0))
	check(common_again == common_after, "repeated snapshot does not duplicate cards")
	check(not SERVICE.apply_reward_snapshot({"gold": 1, "diamonds": 1, "skins": [], "revision": 11, "card_bank": {"common": "many"}}), "reject malformed card bank")
	print("SERVER_ECONOMY_TESTS ", "PASS" if errors == 0 else "FAIL")
	get_tree().quit(0 if errors == 0 else 1)
