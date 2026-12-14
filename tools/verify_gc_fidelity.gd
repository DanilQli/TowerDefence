extends SceneTree
## Глубокая верификация: константы-снапшот (оригинал) == GameConstants из JSON.
## Строго по ТИПАМ (int/float/string) и типам КЛЮЧЕЙ. Запуск: -s res://tools/verify_gc_fidelity.gd
const NAMES := [
	"DATA_ENEMY", "POST_BATTLE_REWARDS", "PriseUnblockCard", "DATA_TOWER",
	"NUMBER_LEVEL_PROMOTION", "NUMBER_EXPERIENCE_PROMOTION", "NEED_PROMOTION_STAR_LEVEL",
	"PROMOTION_LEVEL", "NUMBER_EXPERIENCE_GLORY", "ID_GIFT_GLORY",
	"CARDS_MASTERY_NEED_XP_LVL", "CARDS_MASTERY_MODIFICATOR_LVL",
	"DATA_ENEMY_BOSS", "TASKS_INFO",
]
var diffs := 0
var checked := 0

func _init() -> void:
	var snap = load("res://tools/_orig_gc_snapshot.gd")
	var inst = load("res://Systems/GameConstants.gd").new()
	for n in NAMES:
		_cmp(snap.get(n), inst.get(n), n)
	print("FIDELITY checked=", checked, " diffs=", diffs)
	quit(0 if diffs == 0 else 1)

func _cmp(a, b, path: String) -> void:
	checked += 1
	if typeof(a) != typeof(b):
		diffs += 1
		print("TYPE_DIFF ", path, ": ", typeof(a), " vs ", typeof(b), " (", a, " vs ", b, ")")
		return
	if a is Dictionary:
		if a.size() != b.size():
			diffs += 1
			print("SIZE_DIFF ", path, ": ", a.size(), " vs ", b.size())
			return
		for k in a:
			if not b.has(k):
				diffs += 1
				print("KEY_MISSING ", path, " key=", k, " (", typeof(k), ")")
				continue
			_cmp(a[k], b[k], path + "/" + str(k))
	elif a is Array:
		if a.size() != b.size():
			diffs += 1
			print("LEN_DIFF ", path, ": ", a.size(), " vs ", b.size())
			return
		for i in a.size():
			_cmp(a[i], b[i], path + "[" + str(i) + "]")
	else:
		if a != b:
			diffs += 1
			print("VAL_DIFF ", path, ": ", a, " vs ", b)
