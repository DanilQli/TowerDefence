# Скрин: промо-скин на всех уровнях (верхний ряд) и базовый скин ракеты
# (нижний ряд) — чтобы видно было, что размеры совпадают.
extends Node

var out_path := "/tmp/stages.png"


func _ready() -> void:
	for arg in OS.get_cmdline_user_args():
		if arg.begins_with("--out="):
			out_path = arg.substr(6)
	var service = load("res://Systems/SkinService.gd")
	service.grant_promo_skin("Turret_2T1", "promo_star_bunny")

	var bg := ColorRect.new()
	bg.color = Color(0.10, 0.13, 0.19)
	bg.set_anchors_preset(Control.PRESET_FULL_RECT)
	add_child(bg)
	var root := Node2D.new()
	root.position = Vector2(70, 120)
	add_child(root)

	var scene := load("res://Scenes/Turrets/Turret_2T1.tscn") as PackedScene
	var stages: Array = load("res://Scenes/Turrets/TowerLevelAssets.gd").LEVEL_TO_STAGE
	for row in range(2):
		var skin: String = "promo_star_bunny" if row == 0 else "default"
		service.select_skin("Turret_2T1", skin)
		for lvl in range(stages.size()):
			if lvl >= 5:
				continue
			var tower = scene.instantiate()
			tower.turret_id = "Turret_2T1"
			tower.type = "Turret_2T1"
			tower.id = 1
			tower.position = Vector2(lvl * 250, row * 330)
			root.add_child(tower)
			tower.set_physics_process(false)
			tower.current_lvl = lvl
			var label := Label.new()
			label.text = "%s · ур. %d" % ["промо" if row == 0 else "базовый", lvl + 1]
			label.position = Vector2(lvl * 250 - 30, row * 330 + 90)
			label.add_theme_font_size_override("font_size", 20)
			root.add_child(label)
	for i in range(30):
		await get_tree().process_frame
	var image: Image = get_viewport().get_texture().get_image()
	image.save_png(out_path)
	print("shot saved ", out_path)
	get_tree().quit()
