extends SceneTree
## Дамп констант-таблиц GameConstants в JSON (tools/dump_gc.gd <имя_файла_результа>).
## Запуск: godot --headless -s tools/dump_gc.gd -- out.json
const NAMES := [
	"DATA_ENEMY", "POST_BATTLE_REWARDS", "PriseUnblockCard", "DATA_TOWER",
	"NUMBER_LEVEL_PROMOTION", "NUMBER_EXPERIENCE_PROMOTION", "NEED_PROMOTION_STAR_LEVEL",
	"PROMOTION_LEVEL", "NUMBER_EXPERIENCE_GLORY", "ID_GIFT_GLORY",
	"CARDS_MASTERY_NEED_XP_LVL", "CARDS_MASTERY_MODIFICATOR_LVL",
	"DATA_ENEMY_BOSS", "TASKS_INFO",
]

func _init() -> void:
	var out := {}
	var gc = load("res://Systems/GameConstants.gd")
	for n in NAMES:
		out[n] = gc.get(n)
	var f := FileAccess.open(str(OS.get_cmdline_user_args()[0]) if OS.get_cmdline_user_args().size() > 0 else "user://gc_dump.json", FileAccess.WRITE)
	f.store_string(JSON.stringify(out, "  "))
	f.close()
	quit(0)
