# Tests/ProgressBindTests.gd
## При регистрации прогресс привязывается явной кнопкой
## «Привязать прогресс к аккаунту», а не выбором варианта в диалоге.
extends Node

const DIALOG_PATH := "res://Systems/ProgressBindDialog.gd"
var errors: int = 0


func check(ok: bool, msg: String) -> void:
	if ok:
		print("PASS: ", msg)
	else:
		errors += 1
		printerr("FAIL: ", msg)


func _new_dialog(local_summary: Dictionary, cloud_summary: Dictionary) -> CanvasLayer:
	var dialog: CanvasLayer = load(DIALOG_PATH).new()
	dialog.call("setup", local_summary, cloud_summary, 0)
	add_child(dialog)
	return dialog


func _ready() -> void:
	# Подписи диалога локализованы, а тест проверяет русскую версию.
	TranslationServer.set_locale("ru")
	await get_tree().process_frame

	var local_sum := {"levels": 12, "stars": 40, "coins": 1234, "glory": 7}

	# --- 1. Диалог привязки: одна явная кнопка ------------------------------
	var dialog := _new_dialog(local_sum, {})
	await get_tree().process_frame
	await get_tree().process_frame

	var bind_button: Button = dialog.find_child("BindProgressButton", true, false) as Button
	var fresh_button: Button = dialog.find_child("StartFreshButton", true, false) as Button
	check(bind_button != null, "есть кнопка привязки прогресса")
	check(fresh_button != null, "есть кнопка «Начать заново»")
	check(bind_button != null and bind_button.text == "Привязать прогресс к аккаунту",
		"кнопка названа явно: %s" % (bind_button.text if bind_button != null else "нет"))
	check(bind_button != null and fresh_button != null and bind_button.custom_minimum_size.y > fresh_button.custom_minimum_size.y,
		"кнопка привязки — главная (крупнее)")
	check(dialog.find_child("LocalSummary", true, false) != null, "видно, что именно привязывается")
	var summary_label: Label = dialog.find_child("LocalSummary", true, false) as Label
	check(summary_label != null and summary_label.text.contains("12") and summary_label.text.contains("1 234"),
		"в сводке есть уровни и монеты: %s" % (summary_label.text if summary_label != null else ""))
	# Кнопок «локальный/облачный» здесь быть не должно — это старый диалог.
	check(dialog.find_child("LocalProgressButton", true, false) == null, "нет старой кнопки «Текущий прогресс»")
	check(dialog.find_child("CloudProgressButton", true, false) == null, "нет старой кнопки «Из облака»")

	var answers: Array[String] = []
	dialog.bind_chosen.connect(func(choice: String) -> void: answers.append(choice))
	# Двойной тап: два нажатия в одном кадре — выбор должен остаться один.
	bind_button.emit_signal("pressed")
	dialog.call("_on_choice", "fresh")
	await get_tree().process_frame
	check(answers == ["bind"], "нажатие привязки отдаёт выбор «bind»: %s" % str(answers))
	check(answers.size() == 1, "второе нажатие в том же кадре игнорируется")

	# --- 2. Отказ: «Начать заново» -----------------------------------------
	var dialog2 := _new_dialog(local_sum, {})
	await get_tree().process_frame
	await get_tree().process_frame
	var fresh2: Button = dialog2.find_child("StartFreshButton", true, false) as Button
	var answers2: Array[String] = []
	dialog2.bind_chosen.connect(func(choice: String) -> void: answers2.append(choice))
	fresh2.emit_signal("pressed")
	await get_tree().process_frame
	check(answers2 == ["fresh"], "нажатие «Начать заново» отдаёт выбор «fresh»: %s" % str(answers2))

	# --- 3. Если в аккаунте уже что-то есть, это видно -----------------------
	var dialog3 := _new_dialog(local_sum, {"levels": 3, "stars": 5, "coins": 100, "glory": 1})
	await get_tree().process_frame
	await get_tree().process_frame
	check(dialog3.find_child("CloudSummary", true, false) != null, "показан и прогресс аккаунта")
	var fresh_hint: Label = dialog3.find_child("FreshHint", true, false) as Label
	check(fresh_hint != null and fresh_hint.text.contains("удалит"), "предупреждение об удалении на месте")

	# --- 3b. Режим входа: тот же экран, другие подписи ---------------------
	var dialog4: CanvasLayer = load(DIALOG_PATH).new()
	dialog4.call("setup", local_sum, {"levels": 3, "stars": 5, "coins": 100, "glory": 1}, 1764000000, "login")
	add_child(dialog4)
	await get_tree().process_frame
	await get_tree().process_frame
	check(str(dialog4.call("mode")) == "login", "экран открылся в режиме входа")
	var bind4: Button = dialog4.find_child("BindProgressButton", true, false) as Button
	var account4: Button = dialog4.find_child("AccountProgressButton", true, false) as Button
	check(bind4 != null and bind4.text == "Привязать прогресс к аккаунту", "при входе тоже есть явная кнопка привязки")
	check(account4 != null and account4.text == "Продолжить с прогрессом аккаунта", "второе действие — продолжить с аккаунтом")
	check(dialog4.find_child("StartFreshButton", true, false) == null, "при входе нет кнопки «Начать заново» (аккаунт не удаляем)")
	check(dialog4.find_child("BindHint", true, false) != null, "при входе предупреждение о замене прогресса аккаунта")
	var cloud_label: Label = dialog4.find_child("CloudSummary", true, false) as Label
	check(cloud_label != null and cloud_label.text.contains("100"), "видно, что лежит в аккаунте")
	var answers4: Array[String] = []
	dialog4.bind_chosen.connect(func(choice: String) -> void: answers4.append(choice))
	account4.emit_signal("pressed")
	await get_tree().process_frame
	check(answers4 == ["cloud"], "«Продолжить с аккаунтом» отдаёт выбор cloud: %s" % str(answers4))

	# --- 4. Флаг регистрации в AuthService ---------------------------------
	var auth = get_node_or_null("/root/AuthService")
	check(auth != null, "AuthService доступен")
	if auth != null:
		var saved: bool = bool(auth.get("last_auth_was_signup"))
		auth.set("last_auth_was_signup", true)
		check(ProgressSync.is_fresh_registration(), "регистрация распознана")
		auth.set("last_auth_was_signup", false)
		check(not ProgressSync.is_fresh_registration(), "обычный вход регистрацией не считается")
		auth.set("last_auth_was_signup", saved)

	# --- 5. Без интерфейса (headless) решения принимаются сами -------------
	var auto_choice: String = await ProgressSync.ask_progress_bind({"gold": 5}, {}, 0)
	check(auto_choice == "bind", "при регистрации без интерфейса прогресс привязывается: %s" % auto_choice)
	var login_auto: String = await ProgressSync.ask_progress_bind({"gold": 5}, {"gold": 9}, 0, "login")
	check(login_auto == "cloud", "при входе без интерфейса берётся прогресс аккаунта: %s" % login_auto)

	# --- 6. Связка в ProgressSync на месте ---------------------------------
	var sync_src: String = FileAccess.get_file_as_string("res://Systems/ProgressSync.gd")
	check(sync_src.contains("ask_progress_bind"), "begin_account_sync умеет спрашивать привязку")
	check(sync_src.contains("is_fresh_registration()"), "ветка регистрации подключена")
	var dialog_src: String = FileAccess.get_file_as_string(DIALOG_PATH)
	check(dialog_src.contains("bind_chosen"), "диалог сообщает выбор сигналом")

	for node in [dialog, dialog2, dialog3, dialog4]:
		if is_instance_valid(node):
			node.queue_free()
	await get_tree().process_frame
	print("PROGRESS_BIND_TESTS ", "PASS" if errors == 0 else "FAIL")
	get_tree().quit(0 if errors == 0 else 1)
