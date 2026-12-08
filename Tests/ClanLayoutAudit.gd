# Tests/ClanLayoutAudit.gd
## Ищем «узкие места» клан-интерфейса: переполнение по ширине, обрезанные
## подписи, слишком маленькие кнопки и шрифты, а также поведение на «худших»
## данных (длинное имя клана, длинные ники, 50 участников, длинное сообщение).
extends Node

const TABS := ["members", "chat", "find", "create"]
var problems: Array[String] = []


func _check_control(c: Control, vp: Vector2, mobile: bool, tab: String) -> void:
	var rect := c.get_global_rect()
	if rect.position.x < -2.0 or rect.end.x > vp.x + 2.0:
		problems.append("X-переполнение %s: %s" % [tab, str(rect)])
	if c is Label:
		var l := c as Label
		if l.autowrap_mode == TextServer.AUTOWRAP_OFF and not l.text.is_empty():
			var font: Font = l.get_theme_font("font")
			var size: int = l.get_theme_font_size("font_size")
			if font != null:
				var need: float = font.get_string_size(l.text, HORIZONTAL_ALIGNMENT_LEFT, -1, size).x
				if need > l.size.x + 2.0:
					problems.append("текст шире блока на %d px (%s): «%s»" % [int(need - l.size.x), tab, l.text.left(30)])
	if mobile and c is Button:
		var b := c as Button
		if b.size.y < 56.0 and not b.text.is_empty():
			problems.append("низкая кнопка %d px (%s): «%s»" % [int(b.size.y), tab, b.text.left(20)])
	if mobile and (c is Label or c is Button) and not (c is Label and (c as Label).text.is_empty()):
		var fs: int = c.get_theme_font_size("font_size")
		if fs > 0 and fs < 20:
			problems.append("мелкий шрифт %d (%s): «%s»" % [fs, tab, str((c as Control).get("text")).left(20)])


func _walk(node: Node, vp: Vector2, mobile: bool, tab: String) -> void:
	for child in node.get_children():
		if child is Control and (child as Control).is_visible_in_tree():
			_check_control(child as Control, vp, mobile, tab)
		_walk(child, vp, mobile, tab)


func _stress(dialog: Node) -> void:
	# Худшие данные: 24 символа в имени, длинные ники, полный клан.
	var clan_raw: Variant = dialog._my_data.get("clan", null)
	if typeof(clan_raw) != TYPE_DICTIONARY:
		dialog._my_data["clan"] = {}
	var clan: Dictionary = dialog._my_data["clan"]
	clan["name"] = "Ночной дозор Севера"
	clan["description"] = "Очень длинное описание клана, которое должно переноситься, а не уезжать за край экрана."
	dialog._my_data["clan"] = clan
	var members: Array = dialog._my_data.get("members", [])
	if members.size() >= 2:
		members[1]["nick"] = "ОченьДлинныйНик"
		members[0]["nick"] = "КомандирДозора"
		dialog._my_data["members"] = members
	var messages: Array = dialog._my_data.get("messages", [])
	if not messages.is_empty():
		messages[0]["text"] = "Длинное сообщение без пробелов: https://example.com/very/long/path/with/many/segments/and_no_spaces_at_all"
		dialog._my_data["messages"] = messages
	var requests: Array = dialog._my_data.get("requests", [])
	if not requests.is_empty():
		requests[0]["nick"] = "ОченьДлинныйНик"
		dialog._my_data["requests"] = requests


func _run(mobile: bool) -> void:
	for tab in TABS:
		problems.clear()
		var host := Node.new()
		get_tree().root.add_child(host)
		var dialog := CanvasLayer.new()
		dialog.set_script(load("res://Systems/ClanDialog.gd"))
		dialog.set_meta("is_mobile", mobile)
		host.add_child(dialog)
		for i in 600:
			if not dialog._my_data.is_empty():
				break
			await get_tree().process_frame
		_stress(dialog)
		var t0: int = Time.get_ticks_msec()
		dialog._set_tab(tab)
		await get_tree().process_frame
		await get_tree().process_frame
		var build_ms: int = Time.get_ticks_msec() - t0
		if build_ms > 120:
			problems.append("медленная отрисовка вкладки %d мс (%s)" % [build_ms, tab])
		var vp: Vector2 = get_viewport().get_visible_rect().size
		_walk(dialog, vp, mobile, tab)
		var mode := "mobile" if mobile else "desktop"
		if problems.is_empty():
			print("OK   [%s/%s]" % [mode, tab])
		else:
			print("WARN [%s/%s] %d" % [mode, tab, problems.size()])
			for p in problems:
				print("     · ", p)
		# Пикер эмблем: 30 картинок, проверяем и его.
		if tab == "create":
			var t1: int = Time.get_ticks_msec()
			dialog._open_emblem_picker()
			for i in 240:
				if dialog.get_node_or_null("Picker") != null:
					break
				await get_tree().process_frame
			await get_tree().process_frame
			var cold_ms: int = Time.get_ticks_msec() - t1
			var picker: Node = dialog.get_node_or_null("Picker")
			if picker != null:
				_walk(picker, vp, mobile, "picker")
				picker.queue_free()
			# Второе открытие — после прогрева кэша эмблем.
			await get_tree().create_timer(0.8).timeout
			var t2: int = Time.get_ticks_msec()
			dialog._open_emblem_picker()
			for i in 240:
				if dialog.get_node_or_null("Picker") != null:
					break
				await get_tree().process_frame
			await get_tree().process_frame
			var warm_ms: int = Time.get_ticks_msec() - t2
			print("     · пикер: холодный %d мс, после прогрева %d мс" % [cold_ms, warm_ms])
			if warm_ms > 80:
				problems.append("пикер эмблем открывается %d мс даже после прогрева" % warm_ms)
		host.queue_free()
		await get_tree().process_frame


func _ready() -> void:
	TranslationServer.set_locale("ru")
	AuthService.current_user = {"uid": "godot-owner", "is_registered": true}
	AuthService.is_authenticated = true
	AuthService.is_guest = false
	var fake := Node.new()
	fake.set_script(load("res://Tests/FakePromoAuth.gd"))
	fake.auth = {"localid": "godot-owner", "idtoken": "owner-token"}
	add_child(fake)
	AuthService._plugin_auth = fake
	await _run(true)
	await _run(false)
	print("CLAN_LAYOUT_AUDIT DONE")
	get_tree().quit()
