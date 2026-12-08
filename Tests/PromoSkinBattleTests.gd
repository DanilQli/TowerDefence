# Tests/PromoSkinBattleTests.gd
## Промо-скин ракеты в бою: не картинка наградной карточки, а полноценный
## набор стадий. Тест поднимает настоящую сцену башни, выбирает скин так же, как
## это делает игрок (SkinService.select_skin), и сверяет спрайт на каждом уровне
## с каталогом: уровень -> стадия -> файл stage_0N.png.
extends Node

const CATALOG = preload("res://Systems/SkinCatalog.gd")
const SERVICE = preload("res://Systems/SkinService.gd")
const LEVEL_ASSETS = preload("res://Scenes/Turrets/TowerLevelAssets.gd")
const TOWER_ID := "Turret_2T1"
const SKIN_ID := "promo_star_bunny"

var errors := 0


func check(ok: bool, msg: String) -> void:
	if ok:
		print("PASS: ", msg)
	else:
		errors += 1
		printerr("FAIL: ", msg)


func _ready() -> void:
	var entry: Dictionary = CATALOG.get_skin(TOWER_ID, SKIN_ID)
	var art: Array = entry.get("art", [])
	check(art.size() == 8, "catalog has 8 stages (%d)" % art.size())

	# Игрок получает скин и надевает его — ровно через реальный сервис.
	check(SERVICE.grant_promo_skin(TOWER_ID, SKIN_ID), "promo skin granted")
	check(SERVICE.select_skin(TOWER_ID, SKIN_ID) == "KEY_SKIN_SAVED", "promo skin equipped")
	check(SERVICE.selected(TOWER_ID) == SKIN_ID, "equipped skin is the promo one")

	var scene := load("res://Scenes/Turrets/Turret_2T1.tscn") as PackedScene
	check(scene != null, "tower scene loads")
	if scene == null:
		print("PROMO_SKIN_BATTLE_TESTS FAIL")
		get_tree().quit(1)
		return
	var tower := scene.instantiate()
	add_child(tower)
	await get_tree().process_frame
	tower.set_physics_process(false)
	# turret_id выставляет TurretFactory при постановке башни — здесь то же самое.
	tower.turret_id = TOWER_ID
	tower.type = TOWER_ID
	tower.id = 1

	var sprite := tower.get_node_or_null("Turret") as Sprite2D
	check(sprite != null, "battle sprite found")

	# current_lvl нулевой (0..9), стадию даёт та же таблица, что и в бою.
	var level_to_stage: Array = LEVEL_ASSETS.LEVEL_TO_STAGE
	var seen: Array = []
	for lvl in range(level_to_stage.size()):
		tower.current_lvl = lvl
		await get_tree().process_frame
		var texture: Texture2D = sprite.texture
		check(texture != null, "display level %d has a battle texture" % (lvl + 1))
		if texture == null:
			continue
		var stage: int = level_to_stage[lvl]
		var expected: Texture2D = art[stage]
		# В бою спрайт — копия ImageTexture (у неё нет resource_path), поэтому
		# сверяем сами пиксели с нужной стадией каталога.
		var want := expected.get_image().get_data()
		var got := texture.get_image().get_data() if texture.get_image() != null else PackedByteArray()
		check(got == want, "display level %d uses stage %d of the promo set" % [lvl + 1, stage + 1])
		if not seen.has(want):
			seen.append(want)
	check(seen.size() == 8, "all eight stages appear across levels (%d)" % seen.size())

	# Ни одна стадия не совпадает с дефолтным спрайтом ракеты — это не подмена
	# обычной картинкой.
	var default_stage: Texture2D = LEVEL_ASSETS.get_stages().get(TOWER_ID, [])[0]
	check(not seen.has(default_stage.get_image().get_data()), "promo stages are not the default sprite")

	tower.queue_free()
	await get_tree().process_frame
	print("PROMO_SKIN_BATTLE_TESTS ", "PASS" if errors == 0 else "FAIL")
	get_tree().quit(0 if errors == 0 else 1)
