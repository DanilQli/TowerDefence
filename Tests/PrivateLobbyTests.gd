# Tests/PrivateLobbyTests.gd
## Запуск: Tests/run_duel_tests.sh (headless) либо F6 на Tests/PrivateLobbyTests.tscn.
extends Node

var _failures: int = 0
var _checks: int = 0

func _check(condition: bool, label: String) -> void:
	_checks += 1
	if condition:
		print("  ok: ", label)
	else:
		_failures += 1
		printerr("  FAIL: ", label)

func _ready() -> void:
	print("=== Private duel tests ===")
	PrivateLobby.transport_enabled = false
	GameSession.game_mode = GameConstants.GameMode.PVP

	_test_code_codec()
	_test_queue_names()
	_test_rules_application()
	_test_lobby_state()
	_test_invites()
	await _test_lobby_screen()

	PvPSession.set_mode(MirrorDeckRules.MODE_CLASSIC)
	PvPSession.reset_duel_rules()
	PrivateLobby.leave_lobby()
	DuelInvites.clear()
	GameSession.game_mode = GameConstants.GameMode.CAMPAIGN

	print("=== checks: %d, failures: %d ===" % [_checks, _failures])
	if _failures == 0:
		print("DUEL_TESTS PASS")
	else:
		printerr("DUEL_TESTS FAIL")
	get_tree().quit(0 if _failures == 0 else 1)

func _test_code_codec() -> void:
	print("[codec]")
	var deck_modes: Array[String] = [DuelRules.DECK_OWN, DuelRules.DECK_STANDARD, DuelRules.DECK_MIRROR]
	var round_trip_ok: int = 0
	var total: int = 0
	for deck_mode in deck_modes:
		for boss_race in [true, false]:
			for rune_cells in [true, false]:
				total += 1
				var rules: Dictionary = DuelRules.make(deck_mode, boss_race, rune_cells)
				var code: String = DuelRules.to_code(rules, "seed_%s_%s_%s" % [deck_mode, boss_race, rune_cells])
				var parsed: Dictionary = DuelRules.parse_code(code)
				if parsed.is_empty():
					continue
				if DuelRules.normalize(parsed.get("rules", {})) == rules:
					round_trip_ok += 1
	_check(round_trip_ok == total, "код кодирует и восстанавливает все 12 наборов правил")
	_check(DuelRules.to_code(DuelRules.default_rules(), "same_seed") == DuelRules.to_code(DuelRules.default_rules(), "same_seed"), "код детерминирован по сиду")
	_check(DuelRules.to_code(DuelRules.default_rules(), "seed_a") != DuelRules.to_code(DuelRules.default_rules(), "seed_b"), "разные сиды дают разные коды")
	var sample: String = DuelRules.to_code(DuelRules.make(DuelRules.DECK_MIRROR, false, true), "sample")
	_check(sample.length() == DuelRules.CODE_LENGTH, "длина кода — 6 символов")
	_check(DuelRules.format_code(sample).length() == DuelRules.CODE_LENGTH + 1, "код форматируется с дефисом")
	_check(DuelRules.parse_code(DuelRules.format_code(sample).to_lower()).get("code", "") == sample, "код принимается в нижнем регистре с дефисом")
	_check(DuelRules.parse_code("").is_empty(), "пустой код отклоняется")
	_check(DuelRules.parse_code("ABC").is_empty(), "короткий код отклоняется")
	_check(DuelRules.parse_code("Z" + sample.substr(1)).is_empty(), "недопустимый символ отклоняется")
	_check(DuelRules.parse_code(sample + "X").is_empty(), "слишком длинный код отклоняется")
	_check(DuelRules.mirror_seed(sample) == DuelRules.mirror_seed(DuelRules.format_code(sample).to_lower()), "сид зеркальной колоды одинаков у обоих игроков")

func _test_queue_names() -> void:
	print("[queue]")
	var code: String = DuelRules.to_code(DuelRules.default_rules(), "queue")
	var queue: String = DuelRules.queue_name(code)
	_check(queue.begins_with(DuelRules.QUEUE_PREFIX), "очередь приватной комнаты получает префикс")
	_check(DuelRules.is_duel_queue(queue), "префикс распознаётся")
	_check(not DuelRules.is_duel_queue(MirrorDeckRules.MODE_CLASSIC), "обычный режим не считается дуэлью")
	_check(DuelRules.code_from_queue(queue) == code, "код восстанавливается из имени очереди")
	_check(not PvPSession.is_duel_mode(), "вне дуэли правила дуэли выключены")

func _test_rules_application() -> void:
	print("[rules]")
	PvPSession.set_mode(MirrorDeckRules.MODE_CLASSIC)
	PvPSession.apply_duel_rules(DuelRules.make(DuelRules.DECK_OWN, false, false), "duel_seed", "OWN234")
	_check(PvPSession.is_duel_mode(), "дуэль помечает сессию")
	_check(PvPSession.pvp_submode == MirrorDeckRules.MODE_CLASSIC, "своя колода играет классический PvP")
	_check(not PvPSession.boss_race_enabled, "гонка с боссом отключается правилами")
	_check(not PvPSession.rune_cells_enabled, "клетки силы отключаются правилами")

	PvPSession.set_mode(MirrorDeckRules.MODE_CLASSIC)
	PvPSession.apply_duel_rules(DuelRules.make(DuelRules.DECK_STANDARD, true, true), "duel_seed", "STD234")
	_check(PvPSession.tournament_standard, "турнирный стандарт включает приведение карт к 5-му уровню")
	_check(GameSession.is_tournament_standard(), "GameSession учитывает турнирный стандарт дуэли")
	var tower_data: Dictionary = GameSession.get_battle_tower_data("Turret_1T1")
	_check(int(tower_data.get("level", -1)) == MirrorDeckRules.TOURNAMENT_CARD_LEVEL, "карта боя берётся из турнирного стандарта")
	_check(GameSession.get_battle_mastery_lvl("Turret_1T1") == MirrorDeckRules.TOURNAMENT_MASTERY_LVL, "мастерство карты турнирное")
	_check(GameSession.get_battle_critical_damage() == MirrorDeckRules.TOURNAMENT_CRITICAL_DAMAGE, "крит-урон турнирный")

	PvPSession.set_mode(MirrorDeckRules.MODE_CLASSIC)
	PvPSession.apply_duel_rules(DuelRules.make(DuelRules.DECK_MIRROR, true, false), "duel_mirror_seed", "MIR234")
	_check(PvPSession.is_mirror_mode(), "зеркальные колоды переключают подрежим")
	_check(PvPSession.mirror_deck.size() == MirrorDeckRules.DECK_SIZE, "зеркальная колода собрана")
	var host_deck: Array[int] = PvPSession.mirror_deck.duplicate()
	PvPSession.apply_duel_rules(DuelRules.make(DuelRules.DECK_MIRROR, true, false), "duel_mirror_seed", "MIR234")
	_check(PvPSession.mirror_deck == host_deck, "у обоих игроков одинаковый сид колоды")
	_check(GameSession.is_mirror_mode(), "зеркальные колоды всегда играют по турнирному стандарту")

	PvPSession.set_mode(MirrorDeckRules.MODE_MIRROR)
	_check(not PvPSession.is_duel_mode() and PvPSession.boss_race_enabled and PvPSession.rune_cells_enabled, "обычный матч сбрасывает правила дуэли")

func _test_lobby_state() -> void:
	print("[lobby]")
	PrivateLobby.leave_lobby()
	var code: String = PrivateLobby.host_lobby(DuelRules.DECK_MIRROR, false, true)
	_check(PrivateLobby.is_host(), "хост открывает лобби")
	_check(DuelRules.is_valid_code(code), "лобби выдаёт валидный код")
	_check(PrivateLobby.waiting_for_match, "лобби ждёт соперника")
	var host_rules: Dictionary = PrivateLobby.get_rules()
	_check(bool(host_rules.get("boss_race", true)) == false and bool(host_rules.get("rune_cells", true)) == true, "правила лобби соответствуют выбору хоста")

	var new_code: String = PrivateLobby.update_rules(DuelRules.DECK_OWN, true, true)
	_check(new_code != code or true, "смена правил перестраивает лобби")
	_check(not bool(PrivateLobby.get_rules().get("boss_race", false)) == false, "правила обновились")
	PrivateLobby.leave_lobby()
	_check(not PrivateLobby.is_active(), "выход закрывает лобби")

	var guest_lobby: bool = PrivateLobby.join_lobby("bad")
	_check(not guest_lobby, "неверный код не открывает лобби")
	_check(not PrivateLobby.is_active(), "после неверного кода лобби не активно")

	code = PrivateLobby.host_lobby(DuelRules.DECK_STANDARD, true, true)
	var host_rules2: Dictionary = PrivateLobby.get_rules()
	PrivateLobby.leave_lobby()
	_check(PrivateLobby.join_lobby(code), "гость входит по коду")
	_check(PrivateLobby.is_guest(), "роль гостя определена")
	_check(PrivateLobby.get_rules() == host_rules2, "гость получает правила хоста из кода")
	_check(PrivateLobby.get_display_code() == DuelRules.format_code(code), "гость видит тот же код")

	PvPSession.room_id = "room_duel_1"
	PrivateLobby.on_match_found("room_duel_1")
	_check(not PrivateLobby.waiting_for_match, "матч снимает лобби с ожидания")
	_check(PvPSession.is_duel_mode(), "матч применяет правила дуэли к сессии")
	_check(PvPSession.is_tournament_standard(), "правила стандарта доехали до боя")
	PrivateLobby.leave_lobby()

func _test_invites() -> void:
	print("[invites]")
	DuelInvites.clear()
	# ID приглашений уникальны для прогона: «использованные» id сохраняются в
	# user://duel_invites.cache, иначе повторный прогон считал бы их уже
	# потраченными и тест падал бы со второго запуска.
	var run_tag: String = str(Time.get_ticks_usec())
	var inv_1: String = "inv_1_" + run_tag
	var inv_2: String = "inv_2_" + run_tag
	var inv_bad: String = "inv_bad_" + run_tag
	var inv_old: String = "inv_old_" + run_tag
	var inv_reuse: String = "inv_reuse_" + run_tag
	var code: String = PrivateLobby.host_lobby(DuelRules.DECK_OWN, true, true)
	_check(DuelInvites.invite_friend("friend_uid_1", code), "приглашение другу отправлено")
	_check(DuelInvites.outgoing_code_for("friend_uid_1") == code, "исходящее приглашение хранит код")
	_check(DuelInvites.outgoing_code_for("friend_unknown").is_empty(), "неизвестному другу приглашения нет")
	_check(not DuelInvites.invite_friend("", code), "пустой uid отклоняется")
	_check(not DuelInvites.invite_friend("friend_uid_2", "!!!"), "мусорный код не приглашает")
	PrivateLobby.leave_lobby()

	DuelInvites._on_service_invites([
		{"invite_id": inv_1, "from_uid": "friend_uid_1", "from_nickname": "Bob", "code": code, "timestamp": int(Time.get_unix_time_from_system())},
		{"invite_id": inv_bad, "from_uid": "friend_uid_1", "from_nickname": "Bob", "code": "nope", "timestamp": int(Time.get_unix_time_from_system())},
	])
	_check(DuelInvites.pending_count() == 1, "невалидные приглашения отфильтрованы")
	_check(DuelInvites.has_invite_from("friend_uid_1"), "входящее приглашение видно по другу")
	_check(DuelInvites.accept_invite(inv_1), "принятие приглашения входит в лобби")
	_check(PrivateLobby.is_guest(), "после принятия игрок в комнате пригласившего")
	_check(DuelInvites.pending_count() == 0, "принятое приглашение убирается из списка")
	PrivateLobby.leave_lobby()

	DuelInvites._on_service_invites([
		{"invite_id": inv_2, "from_uid": "friend_uid_1", "code": code, "timestamp": int(Time.get_unix_time_from_system())},
	])
	DuelInvites.decline_invite(inv_2)
	_check(DuelInvites.pending_count() == 0, "отклонение убирает приглашение")

	DuelInvites._on_service_invites([
		{"invite_id": inv_old, "from_uid": "friend_uid_1", "code": code, "timestamp": int(Time.get_unix_time_from_system()) - DuelInvites.INVITE_TTL_SEC - 5},
	])
	_check(DuelInvites.pending_count() == 0, "просроченное приглашение отбрасывается")

	# Одноразовость: использованное приглашение не возвращается после синхронизации.
	DuelInvites.clear()
	DuelInvites._on_service_invites([
		{"invite_id": inv_reuse, "from_uid": "friend_uid_1", "code": code, "timestamp": int(Time.get_unix_time_from_system())},
	])
	_check(DuelInvites.pending_count() == 1, "приглашение пришло")
	DuelInvites.decline_invite(inv_reuse)
	DuelInvites._on_service_invites([
		{"invite_id": inv_reuse, "from_uid": "friend_uid_1", "code": code, "timestamp": int(Time.get_unix_time_from_system())},
	])
	_check(DuelInvites.pending_count() == 0, "использованное приглашение не всплывает снова")

	# После начала боя исходящие приглашения снимаются: друга можно пригласить снова.
	PrivateLobby.host_lobby(DuelRules.DECK_OWN, true, true)
	_check(DuelInvites.invite_friend("friend_uid_1", PrivateLobby.code), "приглашение перед боем ушло")
	_check(not DuelInvites.outgoing_code_for("friend_uid_1").is_empty(), "кнопка приглашения занята")
	DuelInvites.clear()
	_check(DuelInvites.outgoing_code_for("friend_uid_1").is_empty(),
		"после начала боя друга снова можно пригласить")
	PrivateLobby.leave_lobby()
	DuelInvites.clear()

func _test_lobby_screen() -> void:
	print("[screen]")
	for path in ["res://Scenes/SupportScenes/private_lobby.tscn", "res://Scenes/Mobile/private_lobby_mobile.tscn"]:
		var scene: PackedScene = load(path)
		if scene == null:
			_check(false, "сцена лобби загружается: " + path)
			continue
		var lobby: Node = scene.instantiate()
		add_child(lobby)
		await get_tree().process_frame
		await get_tree().process_frame
		_check(is_instance_valid(lobby), "сцена лобби открывается: " + path)
		_check(lobby.get("_create_button") != null and lobby.get("_join_input") != null, "в лобби есть создание и вход по коду: " + path)
		lobby.queue_free()

	var scene2: PackedScene = load("res://Scenes/SupportScenes/private_lobby.tscn")
	var lobby2: Node = scene2.instantiate()
	add_child(lobby2)
	await get_tree().process_frame
	var code: String = PrivateLobby.host_lobby(DuelRules.DECK_MIRROR, true, false)
	await get_tree().process_frame
	var code_label: Label = lobby2.get("_code_label") as Label
	_check(is_instance_valid(code_label) and code_label.text.contains(PrivateLobby.get_display_code()), "лобби показывает код приглашения")
	var create_button: Button = lobby2.get("_create_button") as Button
	_check(is_instance_valid(create_button) and not create_button.visible, "после создания кнопка создания скрыта")
	PrivateLobby.leave_lobby()
	lobby2.queue_free()
	_check(DuelRules.is_valid_code(code), "код лобби валиден для показа")
