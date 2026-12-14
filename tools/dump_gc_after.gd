extends SceneTree
## Дамп ТАБЛИЦ GameConstants ПОСЛЕ миграции в JSON (через инстанс — иначе _init не выполняется).
const NAMES := [
	"DATA_ENEMY", "POST_BATTLE_REWARDS", "PriseUnblockCard", "DATA_TOWER",
	"NUMBER_LEVEL_PROMOTION", "NUMBER_EXPERIENCE_PROMOTION", "NEED_PROMOTION_STAR_LEVEL",
	"PROMOTION_LEVEL", "NUMBER_EXPERIENCE_GLORY", "ID_GIFT_GLORY",
	"CARDS_MASTERY_NEED_XP_LVL", "CARDS_MASTERY_MODIFICATOR_LVL",
	"DATA_ENEMY_BOSS", "TASKS_INFO",
]

func _init() -> void:
	var out := {}
	var gc_script = load("res://Systems/GameConstants.gd")
	var inst = gc_script.new()
	for n in NAMES:
		out[n] = inst.get(n)
	var args := OS.get_cmdline_user_args()
	var path := str(args[0]) if args.size() > 0 else "user://gc_after.json"
	var f := FileAccess.open(path, FileAccess.WRITE)
	f.store_string(JSON.stringify(out, "  "))
	f.close()
	quit(0)
