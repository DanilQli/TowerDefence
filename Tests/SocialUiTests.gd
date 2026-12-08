extends Node
var failures := 0
func check(ok: bool, message: String) -> void:
	if not ok:
		failures += 1
		printerr("FAIL: ", message)
	else:
		print("PASS: ", message)
func _ready() -> void:
	for mobile in [false, true]:
		var panel := VBoxContainer.new()
		panel.set_script(load("res://Systems/ReferralPanel.gd"))
		panel.setup(self, mobile)
		add_child(panel)
		await get_tree().process_frame
		panel._render_status({"glory5_count": 4, "friends": [{"uid":"one", "nick":"Friend", "campaign_3stars":3, "glory_level":5, "pvp_wins":1, "claimed":["m1"]}]})
		check(panel._main_progress_bar.value == 4, "progress reflects backend: " + str(mobile))
		check(panel._friends_vbox.get_child_count() == 1, "one friend card: " + str(mobile))
		var card: Node = panel._friends_vbox.get_child(0)
		var actions: Array = card.find_children("*", "Button", true, false)
		check(actions.size() == 5, "five vertically arranged milestones: " + str(mobile))
		if actions.size() == 5:
			check(actions[0].disabled and not actions[1].disabled and actions[3].disabled, "claimed, ready and locked states: " + str(mobile))
			# У каждого задания свой медальон-иконка: раньше строки отличались
			# только текстом, и найти нужное задание глазами было тяжело.
			var icons: Array = card.find_children("*", "TextureRect", true, false)
			var distinct := {}
			for icon in icons:
				if icon.texture != null:
					distinct[icon.texture.resource_path] = true
			check(distinct.size() >= 5, "each milestone has its own icon: " + str(mobile) + " (" + str(distinct.size()) + ")")
			# Медальоны нарисованы панелями с золотой рамкой у готовых наград.
			var medals := 0
			for node in card.find_children("*", "PanelContainer", true, false):
				if node.custom_minimum_size.x >= 40.0 and node.custom_minimum_size.x <= 60.0:
					medals += 1
			check(medals >= 5, "milestone medals rendered: " + str(mobile) + " (" + str(medals) + ")")
		panel.queue_free()
		await get_tree().process_frame
	print("SOCIAL_UI_TESTS ", "PASS" if failures == 0 else "FAIL")
	get_tree().quit(0 if failures == 0 else 1)
