extends Node
## Проба мобильного UI: (1) рейтинг — панель не прижата к верхнему краю
## (safe-area отступы), (2) магазин — кнопка промокода присутствует в шапке.

var fails: Array[String] = []

func _ready() -> void:
	# --- 1) Рейтинг игроков ---
	var lb: Control = load("res://Scenes/Mobile/leaderboard_mobile.tscn").instantiate()
	add_child(lb)
	await get_tree().process_frame
	var panel: Control = lb.get("_panel") as Control
	if panel == null:
		_fail("lb_no_panel")
	else:
		print("UI_PROBE lb panel top=", panel.offset_top, " bottom=", panel.offset_bottom,
			" left=", panel.offset_left, " right=", panel.offset_right)
		# Ветка мобильного layout: верх >= safe-inset (>=20 в этой среде), не 12.
		if panel.offset_top < 13.0:
			_fail("lb_top_flush=" + str(panel.offset_top))
		if panel.offset_bottom > -12.0:
			_fail("lb_bottom=" + str(panel.offset_bottom))
	lb.queue_free()

	# --- 2) Мобильный магазин: кнопка промокода ---
	var shop: Control = load("res://Scenes/Mobile/market_shop_mobile.tscn").instantiate()
	add_child(shop)
	await get_tree().process_frame
	var promo: Button = shop.find_child("PromoButton", true, false) as Button
	if promo == null:
		_fail("shop_no_promo_button")
	else:
		var has_label := false
		for c in _all_nodes(promo):
			if c is Label and ((c as Label).text.contains("Промокод") or (c as Label).text.contains("Promo")):
				has_label = true
		var hdr := promo.get_parent()
		var hdr_sizes := ""
		if hdr != null:
			for ch in hdr.get_children():
				hdr_sizes += " [%s:%s]" % [ch.name, Vector2i(ch.size)]
		print("UI_PROBE shop promo found size=", promo.size, " label=", has_label,
			" visible=", promo.is_visible_in_tree(), " hdr_children=", hdr_sizes)
		if not promo.is_visible_in_tree():
			_fail("promo_not_visible")
		if not has_label:
			_fail("promo_no_label")
	shop.queue_free()

	if fails.is_empty():
		print("UI_PROBE_ALL_PASS")
		get_tree().quit(0)
	else:
		print("UI_PROBE_FAILS ", fails)
		get_tree().quit(1)

func _all_nodes(root: Node) -> Array:
	var out: Array = []
	var stack: Array = [root]
	while not stack.is_empty():
		var n: Node = stack.pop_back()
		out.append(n)
		for c in n.get_children():
			stack.append(c)
	return out

func _fail(msg: String) -> void:
	fails.append(msg)
