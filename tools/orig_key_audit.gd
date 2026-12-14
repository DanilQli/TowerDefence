extends SceneTree
const NAMES := ["DATA_ENEMY", "POST_BATTLE_REWARDS", "PriseUnblockCard", "DATA_TOWER",
	"NUMBER_LEVEL_PROMOTION", "NUMBER_EXPERIENCE_PROMOTION", "NEED_PROMOTION_STAR_LEVEL",
	"PROMOTION_LEVEL", "NUMBER_EXPERIENCE_GLORY", "ID_GIFT_GLORY",
	"CARDS_MASTERY_NEED_XP_LVL", "CARDS_MASTERY_MODIFICATOR_LVL",
	"DATA_ENEMY_BOSS", "TASKS_INFO"]

var str_numeric := 0
var int_keys := 0
var whole_floats := 0
var floats := 0
var ints := 0

func _init() -> void:
	var gc = load("res://tools/_orig_gc_snapshot.gd")
	for n in NAMES:
		_walk(gc.get(n), n)
	print("AUDIT int_keys=", int_keys, " numeric_string_keys=", str_numeric,
		" whole_floats=", whole_floats, " floats=", floats, " ints=", ints)
	quit(0)

func _walk(v, path: String) -> void:
	if v is Dictionary:
		for k in v:
			if typeof(k) == TYPE_STRING and String(k).is_valid_int():
				str_numeric += 1
				print("NUMERIC_STR_KEY: ", path, " key=", k)
			elif typeof(k) == TYPE_INT:
				int_keys += 1
			_walk(v[k], path + "/" + str(k))
	elif v is Array:
		for i in v.size():
			_walk(v[i], path + "[" + str(i) + "]")
	elif typeof(v) == TYPE_FLOAT:
		floats += 1
		if absf(v - roundf(v)) < 0.000001:
			whole_floats += 1
			print("WHOLE_FLOAT: ", path, " = ", v)
	elif typeof(v) == TYPE_INT:
		ints += 1
