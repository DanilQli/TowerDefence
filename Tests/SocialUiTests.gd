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
		panel.queue_free()
		await get_tree().process_frame
	print("SOCIAL_UI_TESTS ", "PASS" if failures == 0 else "FAIL")
	get_tree().quit(0 if failures == 0 else 1)
