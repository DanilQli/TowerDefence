extends Node

func _ready() -> void:
	await get_tree().process_frame
	AuthService.current_user = {"uid":"godot-owner", "is_registered":true}
	load("res://Systems/ClanDialog.gd").open(get_tree().root, true)
	await get_tree().process_frame
	await get_tree().process_frame
	var dlg: Node = get_tree().root.get_node_or_null("ClanDialog")
	dlg.call("_open_emblem_picker")
	await get_tree().process_frame
	await get_tree().process_frame
	var picker: Node = dlg.get_node_or_null("Picker")
	print("PROBE picker=", picker)
	if picker:
		for btn in picker.find_children("*", "Button", true, false):
			if (btn as Button).icon != null:
				print("PROBE btn size=", btn.size, " min=", btn.custom_minimum_size, " id=", btn.get_meta("emblem_id",""))
				break
		var panel: Control = picker.find_children("*", "PanelContainer", true, false)[0]
		print("PROBE panel size=", panel.size)
		var vp: Vector2 = get_viewport().get_visible_rect().size
		print("PROBE viewport=", vp)
	get_tree().quit()
