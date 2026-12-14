extends Node
## Проба панели кланов: ищем элементы, чей min-width шире доступной строки
## (из-за них содержимое «распирает» панель и кнопки справа обрезаются).

const ClanDialogScript = preload("res://Systems/ClanDialog.gd")

var fails: Array[String] = []

func _ready() -> void:
	var host := Control.new()
	host.name = "Host"
	host.set_anchors_preset(Control.PRESET_FULL_RECT)
	add_child(host)
	await get_tree().process_frame

	# Узкое окно: stretch-масштаб даёт vp ≈ 667px — фильтры раньше не влезали.
	get_window().size = Vector2i(300, 650)
	await get_tree().process_frame
	await get_tree().process_frame

	ClanDialogScript.open(host, true)
	await get_tree().process_frame
	await get_tree().process_frame
	await get_tree().create_timer(1.2, false).timeout

	var dlg: Node = host.get_node_or_null("ClanDialog")
	if dlg == null:
		print("CLAN_PROBE_FAIL no_dialog")
		get_tree().quit(1)
		return

	var vp: Vector2 = get_viewport().get_visible_rect().size
	print("CLAN_PROBE viewport=", vp)

	var overflow_count := 0
	for n in _all_nodes(dlg):
		if n is Control:
			var c := n as Control
			if not c.is_visible_in_tree():
				continue
			var minw: float = c.get_combined_minimum_size().x
			var parent_avail: float = -1.0
			if c.get_parent() is Control:
				parent_avail = (c.get_parent() as Control).size.x
			# строка-контейнер, которой не хватает ширины
			if minw > c.size.x + 1.0 and c.size.x > 1.0:
				overflow_count += 1
				print("CLAN_PROBE OVERFLOW_SELF ", _path(c), " min=", minw, " size=", c.size.x)
			# ребёнок шире родителя
			if parent_avail > 1.0 and minw > parent_avail + 1.0 and c.size_flags_horizontal == Control.SIZE_SHRINK_BEGIN:
				print("CLAN_PROBE WIDE_CHILD ", _path(c), " min=", minw, " parent=", parent_avail)

	# явная сверка главного: контент-бокс vs скролл
	var scroll: ScrollContainer = _find_first(dlg, ScrollContainer) as ScrollContainer
	if scroll != null:
		var vbox: VBoxContainer = null
		for ch in scroll.get_children():
			if ch is VBoxContainer:
				vbox = ch
		print("CLAN_PROBE scroll=", scroll.size, " h_scroll_mode=", scroll.horizontal_scroll_mode,
			" vbox=", vbox.size if vbox else "?", " vbox_min=", vbox.get_combined_minimum_size() if vbox else "?")
		if vbox != null:
			for ch in vbox.get_children():
				if ch is Control:
					var cc := ch as Control
					var cm: float = cc.get_combined_minimum_size().x
					print("CLAN_PROBE CHILD ", _path(cc), " min=", cm, " size=", cc.size)
					if cm > scroll.size.x + 1.0:
						print("CLAN_PROBE ROW_TOO_WIDE ", _path(cc), " min=", cm, " scroll_w=", scroll.size.x)
					# вглубь: что внутри карточки распирает строку
					for sub in _all_nodes(cc):
						if sub is Control and sub != cc:
							var sc2 := sub as Control
							var sm: float = sc2.get_combined_minimum_size().x
							if sm > cc.size.x + 1.0:
								print("CLAN_PROBE INNER_WIDE ", _path(sc2), " min=", sm, " card_w=", cc.size.x)

	# ширина панели против вьюпорта
	var panels: Array = []
	for n in _all_nodes(dlg):
		if n is PanelContainer and (n as Control).is_visible_in_tree():
			panels.append(n)
	if not panels.is_empty():
		var p: PanelContainer = panels[0]
		print("CLAN_PROBE panel0=", _path(p), " size=", p.size, " global=", p.get_global_rect())

	print("CLAN_PROBE overflow_self_count=", overflow_count)

	# Фаза 2: сжимаем панель до телефонной ширины и перерисовываем —
	# строка фильтров должна перенестись в колонку, иначе контент
	# снова станет шире окна.
	var dlg2: Node = host.get_child(0)
	var panel2: Control = dlg2.get_node("Backdrop/Panel")
	panel2.offset_right = panel2.offset_right - 920.0
	await get_tree().process_frame
	await get_tree().process_frame
	dlg2.call("_render_active")
	await get_tree().process_frame
	await get_tree().process_frame
	var scroll2: Control = dlg2.get_node("Backdrop/Panel/@VBoxContainer@8/@ScrollContainer@18") \
		if false else null
	# путь к scroll надёжнее искать по дереву
	var found_scroll: Control = null
	var found_vbox: VBoxContainer = null
	for n in _all_nodes(dlg2):
		if n is ScrollContainer and found_scroll == null:
			found_scroll = n
	if found_scroll != null:
		for ch in found_scroll.get_children():
			if ch is VBoxContainer:
				found_vbox = ch
	if found_vbox == null:
		print("CLAN_PROBE_FAILS [\"narrow_no_vbox\"]")
		get_tree().quit(1)
		return
	var n_min: float = found_vbox.get_combined_minimum_size().x
	var n_w: float = found_scroll.size.x
	print("CLAN_PROBE NARROW vbox_min=", n_min, " scroll_w=", n_w, " vbox=", found_vbox.size)
	# кто держит фильтры после перерисовки?
	var filters_card: Control = null
	for ch in found_vbox.get_children():
		if ch is PanelContainer and ch.get_combined_minimum_size().x < 500.0 \
				and ch.get_combined_minimum_size().x > 300.0:
			for sub in _all_nodes(ch):
				if sub is OptionButton:
					filters_card = ch
					break
		if filters_card != null:
			break
	if filters_card != null:
		var holder_kind: String = filters_card.get_child(0).get_class() \
			if filters_card.get_child_count() > 0 else "none"
		print("CLAN_PROBE NARROW filters_card=", _path(filters_card),
			" holder=", holder_kind)
		if holder_kind != "VBoxContainer":
			print("CLAN_PROBE_FAILS [\"filters_not_stacked\"]")
			get_tree().quit(1)
			return
	if n_min > n_w + 1.0:
		print("CLAN_PROBE_FAILS [\"narrow_too_wide\"]")
		get_tree().quit(1)
		return

	if scroll != null:
		var vb: VBoxContainer = null
		for ch in scroll.get_children():
			if ch is VBoxContainer:
				vb = ch
		if vb != null:
			var vb_min: float = vb.get_combined_minimum_size().x
			var sw: float = scroll.size.x
			print("CLAN_PROBE FIT vb_min=", vb_min, " scroll_w=", sw)
			if vb_min > sw + 1.0:
				print("CLAN_PROBE_FAILS [\"content_too_wide\"]")
				get_tree().quit(1)
				return
	print("CLAN_PROBE_ALL_PASS")
	get_tree().quit(0)

func _path(c: Control) -> String:
	var parts: PackedStringArray = []
	var n: Node = c
	while n != null:
		parts.insert(0, str(n.name))
		n = n.get_parent()
	return "/".join(parts)

func _find_first(root: Node, type) -> Node:
	for n in _all_nodes(root):
		if is_instance_of(n, type):
			return n
	return null

func _all_nodes(root: Node) -> Array:
	var out: Array = []
	var stack: Array = [root]
	while not stack.is_empty():
		var n: Node = stack.pop_back()
		out.append(n)
		for c in n.get_children():
			stack.append(c)
	return out
