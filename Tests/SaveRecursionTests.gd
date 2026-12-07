extends Node

func _ready() -> void:
	TasksManager.task_system_ready = true
	TasksManager.task_dirty = true
	TasksManager.daily_task_update_day = TasksManager.get_utc_day()
	TasksManager.daily_task_update_week = TasksManager.daily_task_update_day
	var ok: bool = DataManager.write_file()
	if not ok:
		push_error("Dirty task save failed")
		get_tree().quit(1)
		return
	print("SAVE_RECURSION_TEST_PASS")
	get_tree().quit(0)
