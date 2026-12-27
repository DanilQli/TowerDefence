extends "res://addons/godot-firebase/firestore/firestore_collection.gd"

## Имитирует завершённую задачу GET без сети.
var response_document: Variant = null
var response_error: Dictionary = {}

func _process_request(task: FirestoreTask, _document_id: String, _url: String, _fields: String = "") -> void:
	task.error = response_error
	task.data = response_document
	task._is_finished = true
	task.task_finished.emit()
