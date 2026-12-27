extends SceneTree
## Smoke test for the settings entry points. It does not press the button or
## access the network; it only verifies that both real scenes create the control.

var failures: Array[String] = []


func _init() -> void:
	_run.call_deferred()


func _check(condition: bool, message: String) -> void:
	if not condition:
		failures.append(message)
		print("PROBE FAIL: ", message)


func _run() -> void:
	await process_frame
	await process_frame
	for path in ["res://Scenes/UI/MenuSettings.tscn", "res://Scenes/Mobile/menu_settings_mobile.tscn"]:
		var packed := load(path) as PackedScene
		_check(packed != null, "cannot load " + path)
		if packed == null:
			continue
		var instance := packed.instantiate()
		root.add_child(instance)
		await process_frame
		var button := instance.find_child("BtnCloudUpload", true, false)
		_check(button is Button, "missing cloud upload button in " + path)
		if button is Button:
			_check(not button.text.is_empty(), "empty cloud upload text in " + path)
			_check(not button.text.begins_with("KEY_"), "untranslated cloud upload text in " + path)
		instance.queue_free()
		await process_frame

	TranslationServer.set_locale("ru")
	_check(TranslationServer.translate("KEY_CLOUD_UPLOAD") == "Отправить данные в облако", "RU upload translation missing")
	TranslationServer.set_locale("en")
	_check(TranslationServer.translate("KEY_CLOUD_UPLOAD") == "Send data to cloud", "EN upload translation missing")
	if not failures.is_empty():
		quit(1)
		return
	print("CLOUD_UPLOAD_UI OK desktop=1 mobile=1 translations=1")
	quit(0)
