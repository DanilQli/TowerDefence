extends SceneTree

func _init() -> void:
	_run.call_deferred()

func _run() -> void:
	await process_frame
	await process_frame
	var script: Script = load("res://Tests/firestore_collection_fake.gd")
	if script == null:
		print("PROBE FAIL: cannot load Firestore collection fake")
		quit(1)
		return
	var collection = script.new()
	root.add_child(collection)
	var doc_script: Script = load("res://addons/godot-firebase/firestore/firestore_document.gd")
	var fields := {"uid": Utilities.to_firebase_type("existing_uid")}
	collection.response_document = doc_script.new({
		"fields": fields,
		"name": "projects/audit/databases/(default)/documents/users/existing_uid",
	})
	var response: Dictionary = await collection.get_doc_with_error("existing_uid")
	var document: Variant = response.get("document", null)
	var valid: bool = document != null and document.has_method("get_value")
	valid = valid and str(document.get_value("uid")) == "existing_uid"
	valid = valid and (response.get("error", {}) as Dictionary).is_empty()
	var legacy: Variant = await collection.get_doc("existing_uid")
	valid = valid and legacy != null and str(legacy.get_value("uid")) == "existing_uid"
	# Теперь имитируем отсутствующий документ и проверяем сохранение 404.
	collection.response_document = null
	collection.response_error = {"code": 404, "status": "NOT_FOUND", "message": "missing"}
	var missing: Dictionary = await collection.get_doc_with_error("missing_uid")
	var error_value: Variant = missing.get("error", {})
	valid = valid and missing.get("document", null) == null
	valid = valid and error_value is Dictionary and int((error_value as Dictionary).get("code", 0)) == 404
	var legacy_missing: Variant = await collection.get_doc("missing_uid")
	valid = valid and legacy_missing == null
	collection.queue_free()
	await process_frame
	if not valid:
		print("PROBE FAIL: Firestore get_doc_with_error regression")
		quit(1)
		return
	print("FIRESTORE_ADDON OK success=1 legacy_get_doc=1 error_404=1")
	quit(0)
