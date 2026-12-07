extends Node
const OPS = preload("res://Systems/PendingClanOperation.gd")
const STORAGE = preload("res://Systems/AccountStorage.gd")
var errors := 0
func check(ok: bool, label: String) -> void:
	if ok: print("PASS: ",label)
	else:
		errors += 1
		printerr("FAIL: ",label)
func _ready() -> void:
	var slug := "pending-operation-test"
	var route := "/api/clan/create"
	DirAccess.remove_absolute(ProjectSettings.globalize_path(STORAGE.path_for(OPS.FILE, slug)))
	var payload := {"name":"Test Clan","nick":"A"}
	var first: String = OPS.begin(route,payload,slug)
	check(first.length() == 32,"operation id persisted")
	check(OPS.begin(route,payload,slug) == first,"same operation reuses persisted key")
	check(not OPS.finish(route,"wrong-key",slug),"wrong response cannot clear operation")
	check(OPS.begin(route,payload,slug) == first,"wrong response preserves key")
	check(OPS.finish(route,first,slug),"matching success clears key")
	var second: String = OPS.begin(route,payload,slug)
	check(second.length() == 32 and second != first,"new completed action receives new key")
	DirAccess.remove_absolute(ProjectSettings.globalize_path(STORAGE.path_for(OPS.FILE, slug)))
	print("PENDING_CLAN_OPERATION_TESTS ","PASS" if errors == 0 else "FAIL")
	get_tree().quit(0 if errors == 0 else 1)
