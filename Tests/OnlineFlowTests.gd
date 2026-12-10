# Tests/OnlineFlowTests.gd
## Сквозная проверка сетевого пути клиента против тестового релея (Tests/run_online_tests.sh).
## Релей реализует протокол боевого сервера: find_match → match_found → ready → game_start
## → update_state → opponent_state → spell_cast → opponent_spell_cast → game_over → game_finished.
extends Node

var _failures: int = 0
var _checks: int = 0

var _match_room: String = ""
var _match_mode: String = ""
var _started_waves: Array = []
var _opponent_state: Dictionary = {}
var _opponent_spell: Dictionary = {}
var _finished_winner: String = ""
var _search_failed: bool = false

func _check(condition: bool, label: String) -> void:
	_checks += 1
	if condition:
		print("  ok: ", label)
	else:
		_failures += 1
		printerr("  FAIL: ", label)

func _ready() -> void:
	print("=== Online flow tests ===")
	GameSession.game_mode = GameConstants.GameMode.PVP
	NetworkManager.match_found.connect(_on_match_found)
	NetworkManager.search_failed.connect(_on_search_failed)
	NetworkManager.game_started.connect(_on_game_started)
	NetworkManager.game_state_updated.connect(_on_game_state)
	NetworkManager.opponent_spell_cast.connect(_on_opponent_spell)
	NetworkManager.game_finished.connect(_on_game_finished)

	await _test_classic_match()
	await _test_mirror_match()
	await _test_modifiers_match()
	await _test_duel_lobby()
	_test_net_throttle()
	_test_pvp_reward_chest()
	_test_server_url_resolution()
	_test_connection_messages()
	_test_protocol_handshake()
	await _test_connection_overlay()

	print("=== checks: %d, failures: %d ===" % [_checks, _failures])
	if _failures == 0:
		print("ONLINE_TESTS PASS")
	else:
		printerr("ONLINE_TESTS FAIL")
	get_tree().quit(0 if _failures == 0 else 1)

func _wait_connected(timeout_sec: float = 8.0) -> bool:
	NetworkManager.connect_to_server()
	var deadline: float = Time.get_ticks_msec() / 1000.0 + timeout_sec
	while Time.get_ticks_msec() / 1000.0 < deadline:
		await get_tree().process_frame
		if NetworkManager.connected:
			return true
	return false

func _wait_until(predicate: Callable, timeout_sec: float = 6.0) -> bool:
	var deadline: float = Time.get_ticks_msec() / 1000.0 + timeout_sec
	while Time.get_ticks_msec() / 1000.0 < deadline:
		await get_tree().process_frame
		if bool(predicate.call()):
			return true
	return false

func _test_classic_match() -> void:
	print("[classic]")
	_check(await _wait_connected(), "клиент соединяется с сервером (локальный релей)")
	_reset_capture()
	PvPSession.set_mode(MirrorDeckRules.MODE_CLASSIC)
	NetworkManager.start_search(MirrorDeckRules.MODE_CLASSIC)
	_check(await _wait_until(func() -> bool: return not _match_room.is_empty()), "получен match_found")
	_check(PvPSession.room_id == "room_test_1", "room_id записан в PvPSession")
	_check(PvPSession.opponent_id == "opponent_test" and PvPSession.player_id == "me_test", "идентификаторы соперника и игрока заполнены")
	_check(PvPSession.pvp_submode == MirrorDeckRules.MODE_CLASSIC, "режим боя подтверждён сервером")
	_check(not _search_failed, "поиск не упал")

	NetworkManager.set_ready()
	_check(await _wait_until(func() -> bool: return not _started_waves.is_empty()), "получен game_start с волнами")

	NetworkManager.send_game_state(87, 250.0, 3, [{"id": "Turret_1T1"}], [])
	_check(await _wait_until(func() -> bool: return not _opponent_state.is_empty()), "получено состояние соперника")
	_check(int(_opponent_state.get("wave", 0)) == 2, "волна соперника разобрана")

	NetworkManager.send_spell_cast("spell_1", Vector2(111.0, 222.0), 140.0)
	_check(await _wait_until(func() -> bool: return not _opponent_spell.is_empty()), "получено заклинание соперника")
	_check(is_equal_approx(float(_opponent_spell.get("x", 0.0)), 111.0), "координаты заклинания соперника совпадают")

	NetworkManager.send_game_state(0, 0.0, 5, [], [])
	_check(await _wait_until(func() -> bool: return not _finished_winner.is_empty()), "поражение отправлено и получен game_finished")
	_check(_finished_winner == "opponent_test", "победитель боя определён")

func _test_mirror_match() -> void:
	print("[mirror]")
	_reset_capture()
	NetworkManager.cancel_search()
	await get_tree().process_frame
	NetworkManager.start_search(MirrorDeckRules.MODE_MIRROR)
	_check(await _wait_until(func() -> bool: return not _match_room.is_empty()), "зеркальный поиск находит матч")
	_check(PvPSession.is_mirror_mode(), "зеркальный подрежим выставлен")
	_check(PvPSession.mirror_deck.size() == MirrorDeckRules.DECK_SIZE, "зеркальная колода собрана по сиду комнаты")
	_check(not PvPSession.mirror_spell_id.is_empty(), "зеркальное заклинание подготовлено")
	var expected: Array[int] = MirrorDeckRules.generate_deck_from_seed(PvPSession.room_id)
	_check(PvPSession.mirror_deck == expected, "колода детерминирована от room_id (как у соперника)")

func _test_modifiers_match() -> void:
	print("[modifiers]")
	_reset_capture()
	NetworkManager.cancel_search()
	await get_tree().process_frame
	NetworkManager.start_search(MirrorDeckRules.MODE_MODIFIERS)
	_check(await _wait_until(func() -> bool: return not _match_room.is_empty()), "поиск режима модификаторов находит матч")
	_check(PvPSession.is_modifiers_mode(), "подрежим модификаторов выставлен")
	_check(ModifierSystem.is_active() and ModifierSystem.active.size() == ModifierSystem.MODIFIERS_PER_BATTLE, "пара модификаторов выдана по сиду комнаты")

func _test_duel_lobby() -> void:
	print("[duel lobby]")
	_reset_capture()
	NetworkManager.cancel_search()
	await get_tree().process_frame
	var lobby_failed_key: Array = [""]
	PrivateLobby.transport_enabled = true
	PrivateLobby.lobby_failed.connect(func(reason: String) -> void: lobby_failed_key[0] = reason)
	var code: String = PrivateLobby.host_lobby(DuelRules.DECK_STANDARD, true, false)
	_check(not code.is_empty(), "лобби создано и код сформирован")
	_check(await _wait_until(func() -> bool: return not _match_room.is_empty()), "клиент получил матч своего приватного лобби")
	_check(PvPSession.duel_code == DuelRules.normalize_code(code), "правила лобби применены к сессии")
	_check(PvPSession.is_tournament_standard(), "турнирная колода из правил лобби учтена")
	_check(not PrivateLobby.waiting_for_match, "лобби перестало ждать соперника")
	PrivateLobby.leave_lobby()

func _test_net_throttle() -> void:
	print("[throttle]")
	var throttle = load("res://Systems/NetThrottle.gd").new()
	var sends: int = 0
	for _i in range(60):
		if throttle.should_send(1.0 / 60.0):
			sends += 1
	_check(sends >= 9 and sends <= 11, "на 60 кадрах в секунду уходит ~10 состояний, а не 60 (было: %d)" % sends)
	var burst = load("res://Systems/NetThrottle.gd").new()
	_check(burst.force(), "важные эффекты уходят вне очереди")
	_check(not burst.should_send(0.01), "после внеочередной отправки счётчик сбрасывается")
	var fast = load("res://Systems/NetThrottle.gd").new(0.0)
	_check(fast.interval >= 0.01, "интервал не может быть нулевым")

func _test_server_url_resolution() -> void:
	print("-- адрес сервера --")
	_check(NetworkManager.SOCKET_URL.begins_with("wss://"),
		"основной сервер по TLS: %s" % NetworkManager.SOCKET_URL)
	_check(not NetworkManager.SOCKET_URL.contains("ngrok"),
		"ngrok больше не используется по умолчанию")
	_check(not NetworkManager.SOCKET_URL.contains("127.0.0.1") and not NetworkManager.SOCKET_URL.contains("localhost"),
		"в игре нет запасного адреса на localhost: %s" % NetworkManager.SOCKET_URL)
	_check(NetworkManager.PROTOCOL_VERSION >= 2,
		"клиент объявляет версию протокола %d" % NetworkManager.PROTOCOL_VERSION)
	OS.set_environment("PVP_SERVER", "")
	if FileAccess.file_exists(NetworkManager.SERVER_OVERRIDE_FILE):
		DirAccess.remove_absolute(ProjectSettings.globalize_path(NetworkManager.SERVER_OVERRIDE_FILE))
	_check(NetworkManager.resolve_server_url() == NetworkManager.SOCKET_URL,
		"без переопределений берётся SOCKET_URL")
	OS.set_environment("PVP_SERVER", "wss://example.org:8443")
	_check(NetworkManager.resolve_server_url() == "wss://example.org:8443",
		"переменная окружения PVP_SERVER переопределяет адрес")
	_check(NetworkManager.resolve_api_base_url() == "https://example.org:8443",
		"HTTP-API следует за переопределённым адресом в отладочной сборке")
	OS.set_environment("PVP_SERVER", "")
	_check(NetworkManager.resolve_server_url() == NetworkManager.SOCKET_URL,
		"пустая переменная окружения не ломает адрес")
	var f := FileAccess.open(NetworkManager.SERVER_OVERRIDE_FILE, FileAccess.WRITE)
	if f != null:
		f.store_string('{"url": "ws://192.168.1.10:8765"}')
		f.close()
		_check(NetworkManager.resolve_server_url() == "ws://192.168.1.10:8765",
			"user://server.json переопределяет адрес в отладочной сборке")
		_check(NetworkManager.resolve_api_base_url() == "http://192.168.1.10:8765",
			"HTTP-API берёт тот же хост, что и сокет")
		DirAccess.remove_absolute(ProjectSettings.globalize_path(NetworkManager.SERVER_OVERRIDE_FILE))
	_check(NetworkManager.resolve_server_url() == NetworkManager.SOCKET_URL,
		"после удаления файла снова SOCKET_URL")
	# Боевой сервер HTTP-API не должен зависеть от localhost-переопределений:
	# промокод и кланы обязаны ходить на основной домен.
	_check(not NetworkManager.API_BASE_URL.contains("127.0.0.1") and not NetworkManager.API_BASE_URL.contains("localhost"),
		"HTTP-API по умолчанию без localhost: %s" % NetworkManager.API_BASE_URL)
	var chat_script: GDScript = load("res://Systems/FriendChatDialog.gd")
	var chat_api := str(chat_script.call("get_api_base_url"))
	_check(chat_api == NetworkManager.resolve_api_base_url(),
		"база HTTP-API едина для чата, кланов и промокода: %s" % chat_api)
	# Токен для API берём через единый ожидающий хелпер, а не «как получится».
	_check(AuthService.has_method("await_api_token"),
		"AuthService умеет ждать восстановление Firebase-токена перед запросом")

func _test_connection_messages() -> void:
	print("[connection]")
	var seen: Dictionary = {}
	var watch := func(name: String) -> void: seen[name] = true
	NetworkManager.opponent_disconnected.connect(func(_grace: float) -> void: watch.call("opponent_lost"))
	NetworkManager.opponent_reconnected.connect(func() -> void: watch.call("opponent_back"))
	NetworkManager.reconnected.connect(func() -> void: watch.call("reconnected"))
	NetworkManager.lobby_unavailable.connect(func(_code: String, _reason: String) -> void: watch.call("lobby_unavailable"))
	NetworkManager.game_finished.connect(func(_w: String) -> void: watch.call("finished"))

	PvPSession.room_id = "room_signal_test"
	PvPSession.player_id = "me_signal"
	PvPSession.opponent_id = "opp_signal"
	NetworkManager.begin_battle()
	NetworkManager._handle_server_message({"type": "opponent_disconnected", "grace_seconds": 20.0, "room_id": PvPSession.room_id})
	_check(seen.has("opponent_lost"), "сообщение opponent_disconnected доходит до игры")
	NetworkManager._handle_server_message({"type": "opponent_reconnected", "room_id": PvPSession.room_id})
	_check(seen.has("opponent_back"), "возвращение соперника снимает тревогу")

	NetworkManager._handle_server_message({
		"type": "rejoin_ok",
		"room_id": "room_signal_test",
		"player_index": 1,
		"opponent_id": "opp_signal",
		"my_id": "me_signal",
	})
	_check(seen.has("reconnected"), "успешный реконнект подтверждается игрой")
	_check(PvPSession.player_index == 1, "после реконнекта индекс игрока восстановлен")

	PrivateLobby.transport_enabled = false
	PrivateLobby.host_lobby(DuelRules.DECK_OWN, true, true)
	NetworkManager._handle_server_message({"type": "lobby_not_found", "code": "ABC123", "reason": "host_left"})
	_check(seen.has("lobby_unavailable"), "закрытое лобби приходит как lobby_unavailable")
	_check(PrivateLobby.error_code == "KEY_DUEL_LOBBY_CLOSED", "игроку показывается понятная причина закрытия лобби")
	_check(not PrivateLobby.is_active(), "мёртвое лобби сбрасывается, а не висит вечно")

	NetworkManager._handle_server_message({"type": "game_finished", "winner_id": "me_signal", "reason": "opponent_lost"})
	_check(seen.has("finished"), "финал по обрыву связи доходит до сцены боя")
	_check(not NetworkManager.in_battle, "после финала режим боя выключен")

func _test_protocol_handshake() -> void:
	print("[handshake]")
	var events: Dictionary = {}
	NetworkManager.update_required.connect(func(v: int) -> void: events["update"] = v)
	NetworkManager.auth_failed.connect(func(r: String) -> void: events["auth"] = r)
	NetworkManager.anticheat_warning.connect(func(r: String, s: int) -> void: events["ac"] = "%s/%d" % [r, s])
	NetworkManager.search_failed.connect(func() -> void: events["search_failed"] = true)

	NetworkManager._pending_after_hello.clear()
	NetworkManager._hello_done = false
	NetworkManager._queue_after_hello({"type": "find_match", "mode": "classic"})
	_check(NetworkManager._pending_after_hello.size() == 1,
		"до ответа на hello игровые запросы ждут в очереди")
	NetworkManager._handle_server_message({"type": "hello_ok", "v": NetworkManager.PROTOCOL_VERSION, "auth": "guest"})
	_check(NetworkManager._hello_done, "hello_ok подтверждает версию протокола")
	_check(NetworkManager._pending_after_hello.is_empty(), "после hello_ok очередь уходит на сервер")

	NetworkManager._handle_server_message({"type": "update_required", "v": 99})
	_check(int(events.get("update", 0)) == 99, "требование обновить игру доходит до сцены")
	NetworkManager._handle_server_message({"type": "auth_failed", "reason": "token_required"})
	_check(str(events.get("auth", "")) == "token_required", "отказ входа по токену доходит до игрока")
	NetworkManager._handle_server_message({"type": "anticheat_warning", "reason": "wave_jump", "strikes": 2, "limit": 3})
	_check(str(events.get("ac", "")).begins_with("wave_jump/2"), "предупреждение античита видно игроку")
	NetworkManager._handle_server_message({"type": "server_full", "limit": 400})
	_check(events.has("search_failed"), "перегрузка сервера завершает поиск, а не оставляет его висеть")
	NetworkManager._hello_done = true

func _test_connection_overlay() -> void:
	print("[overlay]")
	var host := Node2D.new()
	add_child(host)
	var overlay: Node = load("res://Systems/PvPConnectionStatus.gd").attach(host)
	host.add_child(overlay)
	await get_tree().process_frame
	var banner: Control = overlay.get("_banner")
	var modal: Control = overlay.get("_modal")
	_check(banner != null and modal != null, "оверлей состояния связи собрал баннер и окно")
	NetworkManager.connection_lost.emit()
	await get_tree().process_frame
	_check(banner.visible, "при потере связи появляется баннер")
	_check(str(overlay.get("_banner_label").text).length() > 0, "в баннере есть текст")
	NetworkManager.reconnecting.emit(2, 3)
	await get_tree().process_frame
	_check(str(overlay.get("_banner_label").text).contains("2"), "баннер показывает номер попытки")
	NetworkManager.opponent_disconnected.emit(20.0)
	await get_tree().process_frame
	_check(banner.visible, "обрыв у соперника тоже показывается баннером")
	NetworkManager.reconnect_failed.emit("timeout")
	await get_tree().process_frame
	_check(modal.visible, "после неудачных попыток появляется окно выхода в меню")
	NetworkManager.reconnected.emit()
	await get_tree().process_frame
	_check(str(overlay.get("_banner_label").text).length() > 0, "успешное переподключение сообщается игроку")
	overlay.queue_free()
	host.queue_free()

func _reset_capture() -> void:
	_match_room = ""
	_match_mode = ""
	_started_waves = []
	_opponent_state = {}
	_opponent_spell = {}
	_finished_winner = ""
	_search_failed = false

func _on_match_found(room_id: String, _player_index: int, _opponent_id: String) -> void:
	_match_room = room_id
	_match_mode = PvPSession.pvp_submode

func _on_search_failed(_reason: String = "") -> void:
	_search_failed = true

func _on_game_started(waves: Array) -> void:
	_started_waves = waves

func _on_game_state(state: Dictionary) -> void:
	_opponent_state = state

func _on_opponent_spell(_spell_id: String, local_pos: Vector2, _radius: float, _from_pos: Vector2) -> void:
	_opponent_spell = {"x": local_pos.x, "y": local_pos.y}

func _on_game_finished(winner_id: String) -> void:
	_finished_winner = winner_id


## После PvP-боя должен открываться сундук с картами, а не только надпись
## «+N карт»: награда обязана отдавать содержимое в виде пар [id, шт.].
func _test_pvp_reward_chest() -> void:
	print("[pvp chest]")
	var saved_data: Dictionary = DataManager.data.duplicate(true)
	var summary: Dictionary = PvpRewards.grant_online(true, 12, 100, 100, 45000)
	_check(summary.has("boxes"), "награда за PvP отдаёт содержимое сундука")
	var boxes: Array = summary.get("boxes", [])
	var total: int = 0
	for pair in boxes:
		if typeof(pair) == TYPE_ARRAY and pair.size() >= 2:
			total += int(pair[1])
	_check(int(summary.get("cards", 0)) == total, "количество карт совпадает с содержимым сундука")
	_check(boxes.is_empty() or typeof(boxes[0]) == TYPE_ARRAY, "содержимое сундука — пары [id, шт.]")
	# Сцены боя должны уметь показать сундук (иначе снова «только надпись»).
	for path in ["res://Scenes/Mobile/pvp_game_scene_mobile.tscn", "res://Scenes/UI/pvp_game_scene.tscn"]:
		var packed: PackedScene = load(path) as PackedScene
		_check(packed != null, "сцена боя загружается: " + path.get_file())
		if packed == null:
			continue
		var node: Node = packed.instantiate()
		_check(node.has_method("_open_reward_chest"), "в бою есть открытие сундука: " + path.get_file())
		node.queue_free()
	DataManager.apply_external_progress(saved_data)
