extends SceneTree

## Regression probe for the lazy skin catalog. It checks the public catalog
## shape without eagerly loading every texture, then resolves representative
## normal, promo, mastery, atlas and default artwork through the UI preview API.

const CATALOG = preload("res://Systems/SkinCatalog.gd")

var _preview
var _done := false
var _failures: Array[String] = []
var _paths := 0
var _entries := 0


func _check(condition: bool, message: String) -> void:
	if not condition:
		_failures.append(message)


func _audit_path(path: String) -> void:
	_paths += 1
	_check(FileAccess.file_exists(path), "missing catalog artwork: " + path)


func _audit_catalog() -> void:
	for tower_id in CATALOG.SKINS.keys():
		var tower_map: Dictionary = CATALOG.SKINS[tower_id]
		for skin_id in tower_map.keys():
			_entries += 1
			var item: Dictionary = tower_map[skin_id]
			var art: Variant = item.get("art", null)
			if art is String:
				_audit_path(art)
			elif art is Array:
				_check(not art.is_empty(), "empty raw art array: %s/%s" % [tower_id, skin_id])
				for path in art:
					_check(path is String, "non-string raw art path: %s/%s" % [tower_id, skin_id])
					if path is String:
						_audit_path(path)
			else:
				_check(false, "raw art is not lazy path data: %s/%s" % [tower_id, skin_id])


func _audit_resolution(number: int, skin_id: String, expected_frames: int, expect_array: bool) -> void:
	var tower_id := "Turret_%dT1" % number
	var item: Dictionary = CATALOG.get_skin(tower_id, skin_id)
	_check(not item.is_empty(), "missing resolved skin: " + tower_id + "/" + skin_id)
	var art: Variant = item.get("art", null)
	if expect_array:
		_check(art is Array, "expected stage array: " + tower_id + "/" + skin_id)
		if art is Array:
			_check(art.size() == expected_frames, "wrong stage count: " + tower_id + "/" + skin_id)
			for texture in art:
				_check(texture is Texture2D, "stage is not a texture: " + tower_id + "/" + skin_id)
	else:
		_check(art is Texture2D, "expected atlas texture: " + tower_id + "/" + skin_id)
	var preview: Texture2D = _preview.for_skin(number, skin_id, 0)
	_check(preview != null, "UI preview is null: " + tower_id + "/" + skin_id)


func _process(_delta: float) -> bool:
	if _done:
		return false
	_done = true
	# SkinPreview depends on autoload identifiers; load it only after the
	# first frame, when SceneTree has registered those autoloads.
	_preview = load("res://Systems/SkinPreview.gd")
	if not (_preview is GDScript and _preview.can_instantiate()):
		_failures.append("SkinPreview did not compile")
		print("SKIN_UI_AUDIT: entries=%d paths=%d failures=%d" % [_entries, _paths, _failures.size()])
		quit(1)
		return false
	_audit_catalog()
	_audit_resolution(1, "skin_01", 8, true)
	_audit_resolution(2, "promo_star_bunny", 9, true)
	_audit_resolution(4, "promo_froststar", 9, true)
	_audit_resolution(4, "promo_coralpearl", 9, true)
	_audit_resolution(5, "promo_voidglass", 9, true)
	_audit_resolution(5, "promo_gildedwings", 9, true)
	_audit_resolution(6, "promo_amethyst", 9, true)
	_audit_resolution(6, "promo_goldmask", 9, true)
	_audit_resolution(7, "promo_voidcore", 9, true)
	_audit_resolution(7, "promo_jadedragon", 9, true)
	_audit_resolution(8, "promo_frostfang", 9, true)
	_audit_resolution(8, "promo_gildedhorn", 9, true)
	_audit_resolution(9, "promo_seraph", 9, true)
	_audit_resolution(9, "promo_razorwheel", 9, true)
	_audit_resolution(10, "promo_royalstar", 9, true)
	_audit_resolution(10, "promo_crimsoncore", 9, true)
	_audit_resolution(11, "promo_gildedrotor", 9, true)
	_audit_resolution(11, "promo_skywing", 9, true)
	_audit_resolution(12, "promo_seraphlyre", 9, true)
	_audit_resolution(13, "promo_origami", 9, true)
	_audit_resolution(18, "promo_sun", 9, true)
	_audit_resolution(18, "promo_starforge", 9, true)
	_audit_resolution(20, "promo_archive", 9, true)
	_audit_resolution(17, "promo_abyss_eye", 9, true)
	_audit_resolution(20, "promo_nautilus", 9, true)
	_audit_resolution(20, "promo_piano", 9, true)
	_audit_resolution(20, "promo_octogem", 9, true)
	_audit_resolution(3, "promo_gildbow", 9, true)
	_audit_resolution(3, "promo_frostbow", 9, true)
	_audit_resolution(13, "promo_skyprism", 9, true)
	_audit_resolution(1, "promo_drakeheart", 9, true)
	_audit_resolution(1, "promo_solarwing", 9, true)
	_audit_resolution(2, "promo_angelwing", 9, true)
	_audit_resolution(2, "promo_voiddrake", 9, true)
	_audit_resolution(14, "promo_dragonring", 9, true)
	_audit_resolution(14, "promo_skyring", 9, true)
	_audit_resolution(15, "promo_voidmaw", 9, true)
	_audit_resolution(15, "promo_skyfeather", 9, true)
	_audit_resolution(16, "promo_solargem", 9, true)
	_audit_resolution(7, "skin_01", 8, true)
	_audit_resolution(7, "xp1", 8, true)
	_audit_resolution(10, "xp2", 8, true)
	_audit_resolution(1, "xp1", 8, true)
	# PromoCodeDialog uses the same resolver for reward icons and captions.
	var promo_script = load("res://Systems/PromoCodeDialog.gd")
	if not (promo_script is GDScript and promo_script.can_instantiate()):
		_failures.append("PromoCodeDialog did not compile")
	else:
		var dialog = promo_script.new()
		var reward: Dictionary = dialog._skin_entry("skin:Turret_2T1:promo_star_bunny")
		var reward_art: Variant = reward.get("art", [])
		_check(reward.get("tower", "") == "Turret_2T1", "promo tower id changed")
		_check(reward.get("key", "") == "promo_star_bunny", "promo skin key changed")
		_check(reward.get("name", "") == "KEY_SKIN_STAR_BUNNY", "promo name key changed")
		_check(reward_art is Array and reward_art.size() == 9, "promo artwork was not resolved")
		if reward_art is Array:
			for texture in reward_art:
				_check(texture is Texture2D, "promo artwork contains a non-texture")
		for spec in [["Turret_4T1", "promo_froststar", "KEY_SKIN_PROMO_FROSTSTAR"], ["Turret_4T1", "promo_coralpearl", "KEY_SKIN_PROMO_CORALPEARL"], ["Turret_5T1", "promo_voidglass", "KEY_SKIN_PROMO_VOIDGLASS"], ["Turret_5T1", "promo_gildedwings", "KEY_SKIN_PROMO_GILDEDWINGS"], ["Turret_6T1", "promo_amethyst", "KEY_SKIN_PROMO_AMETHYST"], ["Turret_6T1", "promo_goldmask", "KEY_SKIN_PROMO_GOLDMASK"], ["Turret_7T1", "promo_voidcore", "KEY_SKIN_PROMO_VOIDCORE"], ["Turret_7T1", "promo_jadedragon", "KEY_SKIN_PROMO_JADEDRAGON"], ["Turret_8T1", "promo_frostfang", "KEY_SKIN_PROMO_FROSTFANG"], ["Turret_8T1", "promo_gildedhorn", "KEY_SKIN_PROMO_GILDEDHORN"], ["Turret_9T1", "promo_seraph", "KEY_SKIN_PROMO_SERAPH"], ["Turret_9T1", "promo_razorwheel", "KEY_SKIN_PROMO_RAZORWHEEL"], ["Turret_10T1", "promo_royalstar", "KEY_SKIN_PROMO_ROYALSTAR"], ["Turret_10T1", "promo_crimsoncore", "KEY_SKIN_PROMO_CRIMSONCORE"], ["Turret_11T1", "promo_gildedrotor", "KEY_SKIN_PROMO_GILDEDROTOR"], ["Turret_11T1", "promo_skywing", "KEY_SKIN_PROMO_SKYWING"], ["Turret_12T1", "promo_seraphlyre", "KEY_SKIN_PROMO_SERAPHLYRE"], ["Turret_13T1", "promo_origami", "KEY_SKIN_ORIGAMI_STAR"], ["Turret_18T1", "promo_sun", "KEY_SKIN_PROMO_SUN"], ["Turret_18T1", "promo_starforge", "KEY_SKIN_PROMO_STARFORGE"], ["Turret_20T1", "promo_archive", "KEY_SKIN_PROMO_ARCHIVE"]]:
			var e: Dictionary = dialog._skin_entry("skin:%s:%s" % [spec[0], spec[1]])
			_check(e.get("tower", "") == spec[0] and e.get("key", "") == spec[1] and e.get("name", "") == spec[2], "promo entry unresolved: " + str(spec[1]))
			var ea: Variant = e.get("art", [])
			_check(ea is Array and ea.size() == 9, "promo artwork unresolved: " + str(spec[1]))
		dialog.free()
	_check(_preview.for_skin(1, "default", 0) != null, "default UI preview is null")
	_check(CATALOG.get_skin("Turret_1T1", "missing").is_empty(), "unknown skin was not empty")
	_check(_preview.for_skin(1, "missing", 0) == null, "unknown UI preview was not null")
	print("SKIN_UI_AUDIT: entries=%d paths=%d failures=%d" % [_entries, _paths, _failures.size()])
	for failure in _failures:
		printerr("SKIN_UI_AUDIT FAIL: " + failure)
	quit(0 if _failures.is_empty() else 1)
	return false
