extends SceneTree
## Проверка runtime-переводов: новые ключи миграции резолвятся в RU и EN.
## Запуск: godot --headless --path . -s Tests/tr_check.gd   (exit 0 = ОК)

const EXPECT := {
	"KEY_FPS_HEADER": ["Частота кадров (экран %d Гц)", "Frame Rate (Display %d Hz)"],
	"KEY_SOUND_ON": ["🔊 Звук: ВКЛ", "🔊 Sound: ON"],
	"KEY_CHEST_RARITY_0": ["Обычные", "Common"],
	"KEY_SPELL_WAVE_RULE": [
		"С каждой новой волной урон заклинания растёт на %d%% от прироста здоровья врагов.",
		"With each new wave, spell damage grows at %d%% of enemy HP growth."
	],
	"KEY_NOT_ENOUGH_DIAMONDS": ["Не хватает ещё %s алмазов", "Need %s more diamonds"],
	"KEY_MY_ACCOUNT_NICK": ["👤 Мой аккаунт (%s)", "👤 My Account (%s)"],
	"KEY_TOWER_FALLBACK": ["Башня %d", "Tower %d"],
	"KEY_ABOUT": ["О приложении", "About the app"],
}

func _init() -> void:
	_run.call_deferred()

func _run() -> void:
	await process_frame
	var fails: Array[String] = []
	# CSV подключён AutoTranslate autoload'ом при старте
	for key in EXPECT:
		TranslationServer.set_locale("ru")
		var ru: String = TranslationServer.translate(key)
		TranslationServer.set_locale("en")
		var en: String = TranslationServer.translate(key)
		var want: Array = EXPECT[key]
		if ru != want[0]:
			fails.append("%s RU: got '%s'" % [key, ru])
		if en != want[1]:
			fails.append("%s EN: got '%s'" % [key, en])
	# форматирование не ломается
	TranslationServer.set_locale("ru")
	var formatted: String = TranslationServer.translate("KEY_FPS_HEADER") % 120
	if formatted != "Частота кадров (экран 120 Гц)":
		fails.append("format RU: got '%s'" % formatted)
	# отсутствующий ключ отдаёт себя (fallback AutoTranslate)
	var missing: String = TranslationServer.translate("KEY_TOTALLY_MISSING_XYZ")
	if missing != "KEY_TOTALLY_MISSING_XYZ":
		fails.append("missing-key fallback broken: '%s'" % missing)
	if fails.is_empty():
		print("TR_CHECK OK (%d keys)" % EXPECT.size())
		quit(0)
	else:
		for f in fails:
			print("TR_FAIL: " + f)
		quit(1)
