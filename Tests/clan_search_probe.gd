extends SceneTree
## Проба вкладки «Найти» кланов (headless): при открытии диалога обязан
## сам запуститься поиск — раньше список был пуст до нажатия кнопки, и
## игрок видел «Кланы не найдены», хотя кланы в базе есть (сервер и БД
## проверены отдельно: clan_search("") отдаёт оба клана).
## Вторая часть — блокирующий индикатор: пока поиск в полёте, кнопка и
## поле отключены, повторное нажатие не создаёт параллельный запрос.
## Запуск: godot --headless --path . -s Tests/clan_search_probe.gd
## (exit 0 = ОК)

const _OPEN_TIMEOUT := 15.0   # ответ /api/clan/my (+ повтор на 401)
const _HTTP_TIMEOUT := 20.0   # запрос + повтор на 401/таймаут

func _init() -> void:
	_run.call_deferred()

func _run() -> void:
	await process_frame
	await process_frame
	var dlg_script: GDScript = load("res://Systems/ClanDialog.gd")
	if dlg_script == null or not dlg_script.can_instantiate():
		print("PROBE FAIL: ClanDialog.gd failed to load")
		quit(1)
		return
	dlg_script.open(root, false)
	var dlg: Node = root.get_node_or_null("ClanDialog")
	if dlg == null:
		print("PROBE FAIL: ClanDialog did not open")
		quit(1)
		return
	# Вкладки и find-рендер появляются из ответа /api/clan/my — ждём их.
	if not await _wait_until(func() -> bool:
			return str(dlg.get("_active_tab")) == "find", _OPEN_TIMEOUT):
		print("PROBE FAIL: find tab never became active (tab='%s')" % str(dlg.get("_active_tab")))
		quit(1)
		return
	# Главная проверка фикса: первый поиск стартует без нажатия кнопки.
	if not await _wait_until(func() -> bool:
			return bool(dlg.get("_search_ran")), 5.0):
		print("PROBE FAIL: auto-search did not start on open")
		quit(1)
		return
	# Ждём завершения автопоиска: все HTTP-запросы диалога освобождены.
	if not await _wait_http_idle(dlg, _HTTP_TIMEOUT):
		print("PROBE FAIL: search HTTP request never completed (%d pending)" % _http_count(dlg))
		quit(1)
		return
	if bool(dlg.get("_search_busy")):
		print("PROBE FAIL: _search_busy stuck after auto-search")
		quit(1)
		return
	# Блокирующий индикатор: кнопка «Найти» и поле доступны после ответа.
	var btn: Variant = dlg.get("_search_btn")
	var inp: Variant = dlg.get("_search_in")
	if not (btn is Button) or not (inp is LineEdit):
		print("PROBE FAIL: _search_btn/_search_in not wired (btn=%s inp=%s)" % [str(btn), str(inp)])
		quit(1)
		return
	if (btn as Button).disabled or not (inp as LineEdit).editable:
		print("PROBE FAIL: search controls still blocked after completion")
		quit(1)
		return
	# Нажимаем «Найти» по-настоящему: busy=true, кнопка и поле блокируются.
	(btn as Button).pressed.emit()
	if not bool(dlg.get("_search_busy")):
		print("PROBE FAIL: _search_busy not set after pressing search")
		quit(1)
		return
	if not (btn as Button).disabled or (inp as LineEdit).editable:
		print("PROBE FAIL: search controls not blocked while request in flight")
		quit(1)
		return
	# Повторный вызов во время полёта не должен создавать второй запрос.
	var pending_before := _http_count(dlg)
	dlg.call("_search_clans", "", "", "")
	if _http_count(dlg) != pending_before:
		print("PROBE FAIL: re-entrant search created a parallel request")
		quit(1)
		return
	# Ждём завершения второго поиска (в headless: 401 → один повтор → 401).
	# busy=false ставит обработчик ответа — он же снимает блокировку кнопки,
	# поэтому отдельный wait по HTTP-детям не нужен (к node уже queue_free).
	if not await _wait_until(func() -> bool:
			return not bool(dlg.get("_search_busy")), _HTTP_TIMEOUT):
		print("PROBE FAIL: second search never completed")
		quit(1)
		return
	# Ответ перерисовал вкладку: старые виджеты освобождены, ссылки берём
	# заново и только после проверки `is` (иначе freed-object cast).
	var btn2: Variant = dlg.get("_search_btn")
	var inp2: Variant = dlg.get("_search_in")
	if not (btn2 is Button) or not (inp2 is LineEdit):
		print("PROBE FAIL: search controls missing after second search")
		quit(1)
		return
	if (btn2 as Button).disabled or not (inp2 as LineEdit).editable:
		print("PROBE FAIL: search controls not re-enabled after completion")
		quit(1)
		return
	var status := ""
	if dlg.get("_status_lbl") is Label:
		status = (dlg.get("_status_lbl") as Label).text
	var results: Array = dlg.get("_results") if typeof(dlg.get("_results")) == TYPE_ARRAY else []
	print("CLAN_SEARCH_PROBE OK  auto_search=1 blocked_during_flight=1 reentrant_ignored=1 results=%d status=\"%s\"" % [results.size(), status])
	quit(0)

func _http_count(dlg: Node) -> int:
	var n := 0
	for c in dlg.get_children():
		if c is HTTPRequest:
			n += 1
	return n

func _wait_http_idle(dlg: Node, timeout_s: float) -> bool:
	var seen := false
	var waited := 0.0
	while waited < timeout_s:
		var pending := _http_count(dlg)
		if pending > 0:
			seen = true
		elif seen:
			return true
		await create_timer(0.2).timeout
		waited += 0.2
	return seen and _http_count(dlg) == 0

func _wait_until(pred: Callable, timeout_s: float) -> bool:
	var waited := 0.0
	while waited < timeout_s:
		if bool(pred.call()):
			return true
		await create_timer(0.2).timeout
		waited += 0.2
	return bool(pred.call())
