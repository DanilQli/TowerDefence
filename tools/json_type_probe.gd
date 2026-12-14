extends SceneTree
func _init() -> void:
	var s := JSON.stringify({"a": 20.0, "b": 20, "c": 0.03, "d": 5})
	print("STRINGIFY: ", s)
	var p = JSON.parse_string(s)
	print("TYPES: a=", typeof(p["a"]), " b=", typeof(p["b"]), " c=", typeof(p["c"]), " d=", typeof(p["d"]), " (2=int 3=float)")
	quit(0)
