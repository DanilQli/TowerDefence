# Tests/ProgressSyncTests.gd
## Слияние облачного прогресса (users/{uid}/progress/save) — Tests/run_progress_tests.sh.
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
	print("=== Cloud progress tests ===")
	_test_merge_scalars()
	_test_merge_unlocks()
	_test_merge_campaign()
	_test_merge_wallet()
	_test_collect_and_apply()
	await _test_dirty_tracking()
	_test_push_skipping()
	_test_presence_gating()
	_test_no_upload_when_cloud_unreadable()
	_test_payload_encoding()
	_test_presence_thresholds()
	_test_gift_cooldown()
	_test_server_rating_sync()
	await _test_friends_leaderboard_queue()
	_test_server_rating_beats_cloud()
	await _test_rating_tab_uses_firebase()
	_test_global_board_packing()
	await _test_global_board_offline()
	_test_session_guard()
	_test_resources_full_sync()
	_test_merge_wallet_fields()
	_test_wallet_trust_rule()
	print("=== checks: %d, failures: %d ===" % [_checks, _failures])
	if _failures == 0:
		print("PROGRESS_TESTS PASS")
	else:
		printerr("PROGRESS_TESTS FAIL")
	get_tree().quit(0 if _failures == 0 else 1)

func _test_merge_scalars() -> void:
	print("[scalars]")
	var merged: Variant = ProgressSync.merge_values({"a": 1, "b": false, "c": "x"}, {"a": 5, "b": true, "c": "y"})
	_check(typeof(merged) == TYPE_DICTIONARY, "словари сливаются в словарь")
	if typeof(merged) == TYPE_DICTIONARY:
		_check(int(merged["a"]) == 5, "числа: берём максимум")
		_check(bool(merged["b"]) is bool and bool(merged["b"]), "булевы флаги: логическое ИЛИ")
		_check(str(merged["c"]) == "x", "строки: непустое локальное значение сохраняется")

func _test_merge_unlocks() -> void:
	print("[unlocks]")
	var local: Dictionary = {
		"Turrets": {"Turret_1T1": {"activity": false, "have": false, "cards": 0, "level": 0, "mastery_lvl": 0, "mastery_xp": 0, "ability": [false, false, false]}},
		"Skins": {"owned": {"Turret_1T1": []}, "selected": {"Turret_1T1": "default"}},
		"Cosmetics": {"owned_frames": ["frame_default"], "equipped_frame": "frame_default"},
	}
	var cloud: Dictionary = {
		"Turrets": {"Turret_1T1": {"activity": true, "have": true, "cards": 7, "level": 3, "mastery_lvl": 2, "mastery_xp": 40, "ability": [true, false, false]}},
		"Skins": {"owned": {"Turret_1T1": ["skin_01"]}, "selected": {"Turret_1T1": "default"}},
		"Cosmetics": {"owned_frames": ["frame_default", "frame_steel"], "equipped_frame": "frame_steel"},
	}
	var merged: Dictionary = ProgressSync.merge_progress(local, cloud, 100, 200)
	var turret: Dictionary = merged["Turrets"]["Turret_1T1"]
	_check(bool(turret["activity"]) and bool(turret["have"]), "разблокированная башня остаётся разблокированной")
	_check(int(turret["cards"]) == 7 and int(turret["level"]) == 3, "карты и уровень берут максимум")
	_check(int(turret["mastery_lvl"]) == 2 and int(turret["mastery_xp"]) == 40, "мастерство из облака не теряется")
	_check(turret["ability"] == [true, false, false], "способности объединяются поэлементно")
	_check("skin_01" in merged["Skins"]["owned"]["Turret_1T1"], "купленные скины объединяются")
	_check("frame_steel" in merged["Cosmetics"]["owned_frames"], "купленные рамки объединяются")
	_check(str(merged["Cosmetics"]["equipped_frame"]) == "frame_steel", "надетый предмет не затирается дефолтом")

func _test_merge_campaign() -> void:
	print("[campaign]")
	var local: Dictionary = {
		"LevelOption": {"level": [true, false, false], "stars": [3, 0, 0]},
		"Promotion": {"progress": [10, 0], "built_tower_types": {"Turret_1T1": 4}},
		"PathOfGlory": {"rewards_level_get": [[0, 0], [0, 0]], "level": 0},
	}
	var cloud: Dictionary = {
		"LevelOption": {"level": [false, true, false], "stars": [1, 2, 0]},
		"Promotion": {"progress": [3, 5], "built_tower_types": {"Turret_1T1": 1, "Turret_2T1": 2}},
		"PathOfGlory": {"rewards_level_get": [[1, 1], [0, 0]], "level": 1},
	}
	var merged: Dictionary = ProgressSync.merge_progress(local, cloud, 10, 20)
	_check(merged["LevelOption"]["level"] == [true, true, false], "пройденные уровни кампании объединяются")
	_check(merged["LevelOption"]["stars"] == [3, 2, 0], "звёзды берут максимум по уровню")
	_check(merged["Promotion"]["progress"] == [10, 5], "прогресс заданий сливается поэлементно")
	_check(int(merged["Promotion"]["built_tower_types"]["Turret_1T1"]) == 4, "счётчики типов башен не уменьшаются")
	_check(int(merged["Promotion"]["built_tower_types"]["Turret_2T1"]) == 2, "новые типы башен из облака добавляются")
	_check(merged["PathOfGlory"]["rewards_level_get"][0] == [1, 1], "вложенные списки наград сливаются")
	_check(int(merged["PathOfGlory"]["level"]) == 1, "уровень пути славы берёт максимум")

func _test_merge_wallet() -> void:
	print("[wallet]")
	var local: Dictionary = {"Resources": {"money": 900, "diamond": 10}, "Turrets": {}}
	var cloud: Dictionary = {"Resources": {"money": 100, "diamond": 50}, "Turrets": {}}
	var cloud_newer: Dictionary = ProgressSync.merge_progress(local, cloud, 100, 500)
	_check(int(cloud_newer["Resources"]["money"]) == 100, "свежее облако перекрывает устаревший локальный кошелёк")
	_check(int(cloud_newer["Resources"]["diamond"]) == 50, "валюта не суммируется и не максимизируется")
	var local_newer: Dictionary = ProgressSync.merge_progress(local, cloud, 900, 100)
	_check(int(local_newer["Resources"]["money"]) == 900, "свежий локальный кошелёк не затирается старым облаком")

func _test_collect_and_apply() -> void:
	print("[collect/apply]")
	var original_data: Dictionary = DataManager.data.duplicate(true)
	var original_money: int = DataManager.data_money
	var snapshot: Dictionary = ProgressSync.collect()
	var snapshot_cards: int = int(snapshot["Turrets"]["Turret_1T1"]["cards"])
	var snapshot_money: int = int(snapshot["Resources"]["money"])
	_check(snapshot.has("Turrets") and snapshot.has("Skins"), "прогресс собирается из сохранения")
	_check(not snapshot.has("Settings") and not snapshot.has("SettingsGame"), "настройки устройства в облако не уходят")
	_check(snapshot["Resources"].has("money"), "кошелёк попадает в прогресс")

	var mutation: Dictionary = DataManager.data.duplicate(true)
	mutation["Turrets"]["Turret_1T1"]["cards"] = snapshot_cards + 7
	mutation["Resources"]["money"] = snapshot_money + 1234
	DataManager.apply_external_progress(mutation)
	_check(int(DataManager.data["Turrets"]["Turret_1T1"]["cards"]) == snapshot_cards + 7, "локальные правки применились к сохранению")

	var restored: bool = ProgressSync.apply_progress(snapshot)
	_check(restored, "слитый прогресс применяется без ошибок")
	_check(int(DataManager.data["Turrets"]["Turret_1T1"]["cards"]) == snapshot_cards, "применение облака перекрывает локальные правки снапшотом")
	_check(int(DataManager.data["Resources"]["money"]) == snapshot_money, "кошелёк восстановлен из снапшота")
	_check(int(DataManager.tower_data["Turret_1T1"]["cards"]) == snapshot_cards, "рантайм пересобран из файла, а не остался старым")
	_check(not ProgressSync._dirty, "применение облака не помечает данные как изменённые")

	DataManager.apply_external_progress(original_data)
	DataManager.data_money = original_money
	DataManager.data["Resources"]["money"] = original_money
	DataManager.write_file()

func _test_dirty_tracking() -> void:
	print("[dirty]")
	ProgressSync._dirty = false
	DataManager.data_money = int(DataManager.data_money)
	DataManager.write_file()
	_check(ProgressSync._dirty, "сохранение игры помечает прогресс к выгрузке в облако")
	_check(ProgressSync.local_updated_at > 0, "время локального изменения запоминается")
	var before: int = ProgressSync.local_updated_at
	await get_tree().create_timer(0.05).timeout
	DataManager.write_file()
	_check(ProgressSync.local_updated_at >= before, "повторное сохранение обновляет метку времени")
	ProgressSync._dirty = false


func _test_push_skipping() -> void:
	print("[push skipping]")
	var payload: Dictionary = ProgressSync.collect()
	_check(not payload.is_empty(), "прогресс собирается для подписи")
	var first: String = ProgressSync.payload_signature(payload)
	var second: String = ProgressSync.payload_signature(ProgressSync.collect())
	_check(first == second and first.length() == 64, "подпись стабильна для одинакового содержимого")

	ProgressSync._last_pushed_signature = first
	_check(ProgressSync.should_skip_push(payload), "неизменённый прогресс не выгружается повторно")
	var changed: Dictionary = payload.duplicate(true)
	changed["Turrets"]["Turret_1T1"]["cards"] = int(changed["Turrets"]["Turret_1T1"]["cards"]) + 3
	_check(not ProgressSync.should_skip_push(changed), "изменённый прогресс выгружается")
	_check(ProgressSync.should_skip_push({}), "пустой прогресс не выгружается")
	ProgressSync._last_pushed_signature = ""

func _test_presence_gating() -> void:
	print("[presence quota]")
	var service = FriendsService
	_check(service != null, "FriendsService доступен")
	if service == null:
		return
	var saved_ui: bool = service.friends_ui_open
	var saved_battle: bool = service.battle_active
	var saved_ui_interval: float = service.presence_ui_interval
	var saved_heartbeat: float = service.presence_heartbeat_interval
	var saved_poll_at: float = service._last_status_poll_at
	var saved_heartbeat_at: float = service._last_heartbeat_at

	service.battle_active = false
	service.friends_ui_open = false
	service._force_presence_refresh = false
	service._last_status_poll_at = 0.0
	service.presence_ui_interval = 30.0
	_check(not service.should_poll_friends_status(1000.0), "без открытого экрана друзей статусы не читаются")

	service.set_friends_ui_open(true)
	_check(service.should_poll_friends_status(1000.0), "при открытом экране друзей статусы читаются")
	service._last_status_poll_at = 1000.0
	_check(not service.should_poll_friends_status(1010.0), "внутри интервала опроса повторного чтения нет")
	_check(service.should_poll_friends_status(1031.0), "после интервала опрос возобновляется")

	service.set_battle_active(true)
	_check(not service.should_poll_friends_status(2000.0), "в бою статусы друзей не читаются")
	_check(not service.should_send_presence_heartbeat(999999.0), "в бою heartbeat тоже молчит")

	service.set_battle_active(false)
	service._last_heartbeat_at = 0.0
	service.presence_heartbeat_interval = 120.0
	_check(service.should_send_presence_heartbeat(200.0), "heartbeat отправляется по интервалу")
	service._last_heartbeat_at = 200.0
	_check(not service.should_send_presence_heartbeat(250.0), "heartbeat не чаще заданного интервала")
	_check(service.should_send_presence_heartbeat(321.0), "после интервала heartbeat снова уходит")

	service.set_friends_ui_open(false)
	_check(not service.friends_ui_open, "закрытие экрана друзей выключает опрос")

	service.friends_ui_open = saved_ui
	service.battle_active = saved_battle
	service.presence_ui_interval = saved_ui_interval
	service.presence_heartbeat_interval = saved_heartbeat
	service._last_status_poll_at = saved_poll_at
	service._last_heartbeat_at = saved_heartbeat_at


## Ошибка чтения облака (правила Firestore) не должна приводить к выгрузке
## локального прогресса поверх облачного.
func _test_no_upload_when_cloud_unreadable() -> void:
	_check(ProgressSync.should_upload_when_cloud_empty(false),
		"пустое облако без ошибки — локальный прогресс выгружается")
	_check(not ProgressSync.should_upload_when_cloud_empty(true),
		"ошибка чтения облака — локальный прогресс НЕ выгружается")


## Прогресс уходит в облако одной JSON-строкой: вложенные массивы, на которых
## Firestore отвечал «arrayValue … cannot start list», больше не отправляются
## как структура и не ломают запись.
func _test_payload_encoding() -> void:
	var payload: Dictionary = {
		"Resources": {"money": 900, "diamond": 12, "token": 0},
		"Tasks": {"daily": {"list": [[1, 2], [3, 4]], "claimed": ["a", "b"]}},
		"Turrets": {"unlocked": [1, 2, 3]},
		"updated": 1764000000,
	}
	var encoded: String = ProgressSync.encode_payload(payload)
	_check(encoded is String and encoded.length() > 0, "полезная нагрузка кодируется в строку")
	_check(not encoded.contains("arrayValue"), "в строке нет firestore-типов (arrayValue)")
	var decoded: Dictionary = ProgressSync.decode_payload(encoded)
	_check(decoded == payload, "кодирование и разбор дают исходный словарь")
	_check(ProgressSync.decode_payload("") == {}, "пустая строка — пустой словарь")
	_check(ProgressSync.decode_payload(null) == {}, "null — пустой словарь")
	_check(ProgressSync.decode_payload("не json") == {}, "мусор в строке — пустой словарь")
	# Старый формат (вложенная карта) обязан читаться: чужие сохранения не теряем.
	_check(ProgressSync.decode_payload(payload) == payload, "старый формат картой читается как есть")
	_check(ProgressSync.encode_payload({}) == "", "пустой прогресс не выгружается")


## Друг не должен «мигать» офлайн между ударами heartbeat: порог онлайна
## обязан быть заметно больше интервала heartbeat.
func _test_presence_thresholds() -> void:
	var service = FriendsService
	_check(service != null, "FriendsService доступен для проверки presence")
	if service == null:
		return
	var saved_heartbeat: float = service.presence_heartbeat_interval
	service.presence_heartbeat_interval = 90.0
	_check(service.online_threshold_seconds() > service.presence_heartbeat_interval,
		"порог «онлайн» больше интервала heartbeat")
	_check(service.online_threshold_seconds() >= 200.0,
		"порог «онлайн» с запасом на лаг сети (≥200 с)")
	service.presence_heartbeat_interval = 600.0
	_check(service.online_threshold_seconds() == 1500.0,
		"порог масштабируется вместе с интервалом heartbeat")
	service.presence_heartbeat_interval = saved_heartbeat


## Кулдаун подарка (7 дней) должен переживать вход: профиль заменяется
## облачным, поэтому кулдаун ещё и лежит в отдельном файле.
func _test_gift_cooldown() -> void:
	var service = FriendsService
	_check(service != null, "FriendsService доступен для проверки кулдауна")
	if service == null:
		return
	var saved_friends: Array = service.friends_list.duplicate(true)
	var saved_cooldowns: Dictionary = service._gift_cooldowns.duplicate(true)
	var saved_profile: Dictionary = ProfileManager.profile_data.duplicate(true) if typeof(ProfileManager.profile_data) == TYPE_DICTIONARY else {}

	service.friends_list = [{"friend_uid": "friend_u1", "status": "accepted"}]
	service._gift_cooldowns = {}
	ProfileManager.profile_data = {"last_gift_sent": {}}
	_check(service.can_send_gift_to("friend_u1"), "подарок доступен, пока его не отправляли")

	var now: int = int(FirebaseHelper.get_timestamp())
	service._remember_gift_cooldown("friend_u1", now)
	_check(not service.can_send_gift_to("friend_u1"), "после подарка отправка заблокирована")
	_check(service.get_gift_cooldown_days("friend_u1") == 7, "кулдаун подарка — 7 дней")
	_check(service.gift_last_sent_at("friend_u1") == now, "время последнего подарка запоминается")

	# Имитация входа: облачный профиль пришёл без last_gift_sent.
	ProfileManager.profile_data = {"last_gift_sent": {}}
	_check(not service.can_send_gift_to("friend_u1"),
		"кулдаун из файла переживает замену профиля облачным")

	# Слияние при загрузке профиля не теряет локальные поля.
	ProfileManager.profile_data = {"last_gift_sent": {}, "claimed_gift_ids": []}
	ProfileManager._merge_sticky_local_fields({
		"last_gift_sent": {"friend_u1": now},
		"claimed_gift_ids": ["gift_1"],
	})
	_check(int(ProfileManager.profile_data["last_gift_sent"].get("friend_u1", 0)) == now,
		"слияние профиля сохраняет кулдаун подарка")
	_check(ProfileManager.profile_data["claimed_gift_ids"].has("gift_1"),
		"слияние профиля сохраняет список забранных подарков")

	# Старый подарок (больше 7 дней) снова доступен.
	service._gift_cooldowns = {"friend_u1": now - 8 * 86400}
	ProfileManager.profile_data = {"last_gift_sent": {}}
	_check(service.can_send_gift_to("friend_u1"), "через 7 дней подарок снова доступен")

	service.friends_list = saved_friends
	service._gift_cooldowns = saved_cooldowns
	ProfileManager.profile_data = saved_profile


## Рейтинг в «Лидерах» и в карточке общего рейтинга должен быть одним числом:
## источник правды — сервер, локальный профиль под него подстраивается.
func _test_server_rating_sync() -> void:
	var net = NetworkManager
	_check(net != null, "NetworkManager доступен для проверки рейтинга")
	if net == null or ProfileManager == null:
		return
	var saved_rating: int = net.my_server_rating
	var known_before: bool = net.my_server_rating_known
	var saved_delta: int = net.last_rating_delta
	var saved_player: String = PvPSession.player_id
	var saved_profile: Dictionary = ProfileManager.profile_data.duplicate(true) if typeof(ProfileManager.profile_data) == TYPE_DICTIONARY else {}

	ProfileManager.profile_data = {"uid": "test_uid", "nickname": "T", "stats": {"rating": 1174}}
	net.my_server_rating = 0
	net._apply_server_rating(1200)
	_check(net.my_server_rating == 1200, "рейтинг из ответа сервера запоминается")

	ProfileManager.apply_server_rating(1200)
	_check(int(ProfileManager.profile_data["stats"]["rating"]) == 1200,
		"локальный профиль принимает серверный рейтинг (1174 → 1200)")
	_check(not (1174 > int(ProfileManager.profile_data["stats"]["rating"])),
		"старое локальное число больше не расходится с серверным")

	# После боя рейтинг берём из ratings{player_id: rating}
	PvPSession.player_id = "me_1"
	net._apply_battle_rating({
		"ratings": {"me_1": 1226, "other": 1174},
		"rating_delta": {"me_1": 26, "other": -26},
	})
	_check(net.my_server_rating == 1226, "после боя рейтинг берётся из ответа сервера")
	_check(net.last_rating_delta == 26, "изменение рейтинга сохраняется для экрана итогов")
	net._apply_battle_rating({"ratings": "не словарь"})
	_check(net.my_server_rating == 1226, "битый ответ не ломает рейтинг")

	# Ноль — тоже настоящий рейтинг (старт игры), а не «сервер промолчал».
	net.my_server_rating = 55
	net.my_server_rating_known = false
	net._apply_server_rating(0)
	_check(net.my_server_rating == 0 and net.my_server_rating_known,
		"ноль принимается как настоящий рейтинг")
	ProfileManager.profile_data = {"uid": "t", "nickname": "T", "stats": {"rating": 40}}
	ProfileManager.apply_server_rating(0)
	_check(int(ProfileManager.profile_data["stats"]["rating"]) == 0,
		"локальный профиль принимает нулевой рейтинг")

	# Офлайн-режимы рейтинг не двигают: он только за онлайн-бои.
	ProfileManager.profile_data = {"uid": "t", "nickname": "T", "stats": {"rating": 120}}
	var ai_result: Dictionary = ProfileManager.record_battle_result(
		GameConstants.GameMode.PVP_AI, true, 10, 500, 20, 3, {"hp_ratio": 1.0})
	_check(int(ProfileManager.profile_data["stats"]["rating"]) == 120,
		"бой с ИИ не меняет рейтинг")
	_check(int(ai_result.get("rating_delta", -1)) == 0,
		"в итогах ИИ-боя нет прибавки рейтинга")

	net.my_server_rating = saved_rating
	net.my_server_rating_known = known_before
	net.last_rating_delta = saved_delta
	PvPSession.player_id = saved_player
	ProfileManager.profile_data = saved_profile


## Два запроса лидерборда друзей подряд (вкладка + подгрузка профилей) должны
## оба получить данные, а не null — иначе UI не обновляется.
func _test_friends_leaderboard_queue() -> void:
	var service = FriendsService
	_check(service != null, "FriendsService доступен для проверки очереди лидерборда")
	if service == null:
		return
	var saved_loading: bool = service.leaderboard_loading
	var saved_stat: String = service.leaderboard_stat_type
	var saved_result: Array = service._leaderboard_last_result.duplicate(true)

	service.leaderboard_loading = false
	service.leaderboard_stat_type = ""
	service._leaderboard_last_result = []

	# Обычный запрос отдаёт список и запоминает его.
	var direct: Variant = await service.get_friends_leaderboard("rating")
	_check(typeof(direct) == TYPE_ARRAY, "обычный запрос лидерборда вернул список")
	_check(typeof(service._leaderboard_last_result) == TYPE_ARRAY,
		"результат запоминается для повторных запросов")

	# Второй запрос во время построения не получает null: он дожидается данных.
	service.leaderboard_loading = true
	service.leaderboard_stat_type = "rating"
	service._leaderboard_last_result = [{"uid": "friend_1", "nickname": "F", "value": 7, "is_me": false}]
	var captured: Array = [null]
	_wait_leaderboard_call(service, "rating", captured)
	await get_tree().process_frame
	service.leaderboard_loading = false
	service.emit_signal("leaderboard_done", service._leaderboard_last_result)
	await get_tree().process_frame
	await get_tree().process_frame
	_check(typeof(captured[0]) == TYPE_ARRAY and (captured[0] as Array).size() == 1,
		"второй запрос дождался готового списка, а не получил null")

	service.leaderboard_loading = saved_loading
	service.leaderboard_stat_type = saved_stat
	service._leaderboard_last_result = saved_result


## Обёртка: await корутины допустим только внутри функции, поэтому ждём так.
func _wait_leaderboard_call(service, stat_type: String, out: Array) -> void:
	out[0] = await service.get_friends_leaderboard(stat_type)


## Облако могло сохранить старый рейтинг (прежний старт 1000). Сервер важнее.
func _test_server_rating_beats_cloud() -> void:
	var net = NetworkManager
	if net == null:
		_check(false, "NetworkManager доступен для проверки приоритета рейтинга")
		return
	var saved_rating: int = net.my_server_rating
	var saved_known: bool = net.my_server_rating_known
	var saved_stats: Dictionary = ProfileManager.profile_data.get("stats", {}).duplicate(true)

	net.my_server_rating = 0
	net.my_server_rating_known = true
	ProfileManager.profile_data["stats"] = {"rating": 1000, "pvp_wins": 0}
	ProfileManager.apply_known_server_rating(true)
	_check(ProfileManager.get_rating() == 0,
		"серверный ноль перекрывает облачную тысячу (сейчас %d)" % ProfileManager.get_rating())

	net.my_server_rating = 75
	ProfileManager.profile_data["stats"] = {"rating": 1000}
	ProfileManager.apply_known_server_rating(true)
	_check(ProfileManager.get_rating() == 75, "серверное значение перекрывает облачное")

	net.my_server_rating = saved_rating
	net.my_server_rating_known = saved_known
	ProfileManager.profile_data["stats"] = saved_stats


## Вкладка «Рейтинг» у друзей берёт очки из Firebase (как и профиль друга) —
## второго источника быть не должно.
func _test_rating_tab_uses_firebase() -> void:
	var service = FriendsService
	if service == null:
		_check(false, "FriendsService доступен для проверки вкладки «Рейтинг»")
		return
	var saved_cache: Dictionary = service._profile_cache.duplicate(true)
	var saved_friends: Array = service.friends_list.duplicate(true)

	service.friends_list = [{"friend_uid": "friend_x", "friend_nickname": "X"}]
	service._profile_cache = {"friend_x": {"nickname": "X", "stats": {"rating": 1200}}}
	var rows: Variant = await service.get_friends_leaderboard("rating")
	_check(typeof(rows) == TYPE_ARRAY, "вкладка «Рейтинг» строится")
	var by_uid: Dictionary = {}
	if typeof(rows) == TYPE_ARRAY:
		for row in (rows as Array):
			if typeof(row) == TYPE_DICTIONARY:
				by_uid[str((row as Dictionary).get("uid", ""))] = int((row as Dictionary).get("value", -1))
	_check(int(by_uid.get("friend_x", -1)) == 1200,
		"у друга то же число, что в его профиле (1200), а не 0")

	service._profile_cache = saved_cache
	service.friends_list = saved_friends


## Общий рейтинг: упаковка документов Firebase в строки таблицы.
func _test_global_board_packing() -> void:
	var service = FriendsService
	if service == null:
		_check(false, "FriendsService доступен для проверки общего рейтинга")
		return
	var rows: Array = [
		{"uid": "aaa", "nickname": "Weak", "rating": 10, "avatar_id": 1, "level": 2, "pvp_wins": 0},
		{"uid": "bbb", "nickname": "Strong", "rating": 300, "avatar_id": 2, "level": 9, "pvp_wins": 4},
	]
	var payload: Dictionary = service._pack_global_board(rows)
	var top: Array = payload.get("top", [])
	_check(top.size() == 2, "в таблицу попали оба игрока")
	if top.size() == 2:
		_check(str((top[0] as Dictionary).get("nick", "")) == "Strong",
			"первым идёт игрок с большим рейтингом")
		_check(int((top[1] as Dictionary).get("rating", -1)) == 10, "рейтинг перенесён в строку")
	_check(int(payload.get("total", 0)) == 2, "всего игроков считается по списку")
	_check(int((payload.get("me", {}) as Dictionary).get("rank", -1)) == 0,
		"если меня нет в списке — место не выдумывается")


## Без входа в аккаунт окно рейтинга не должно быть пустым.
func _test_global_board_offline() -> void:
	var service = FriendsService
	if service == null:
		return
	service.global_board = {}
	service.global_board_at = 0
	var payload: Dictionary = await service.get_global_leaderboard(100, 0.0)
	var top: Array = payload.get("top", [])
	_check(not payload.is_empty(), "общий рейтинг возвращает данные даже без Firebase")
	_check(top.size() >= 1, "в локальном ответе есть хотя бы своя строка")
	_check(int((payload.get("me", {}) as Dictionary).get("rank", 0)) == 1,
		"своё место в локальном ответе — первое")
	service.global_board = {}
	service.global_board_at = 0


## Один активный вход: чужая сессия в облаке означает, что вошли на другом
## устройстве — тогда это устройство выходит из аккаунта.
func _test_session_guard() -> void:
	var guard = get_node_or_null("/root/SessionGuard")
	_check(guard != null, "SessionGuard подключён автозагрузкой")
	if guard == null:
		return
	_check(not str(guard.session_id).is_empty(), "у запуска есть свой идентификатор сессии")
	_check(guard.session_is_ours(String(guard.session_id)), "свою сессию не выкидываем")
	_check(guard.session_is_ours(""), "пустой документ сессии не выкидывает игрока")
	_check(not guard.session_is_ours("other-device-session"),
		"чужая сессия считается вытеснением")


## Кошелёк синхронизируется целиком: раньше уезжали только деньги/валюта,
## и критический урон при входе в аккаунт не подгружался.
func _test_resources_full_sync() -> void:
	print("[resources]")
	var saved_data: Dictionary = DataManager.data.duplicate(true)
	var saved_money: int = DataManager.data_money
	var saved_diamond: int = DataManager.data_diamond
	var saved_crit: int = DataManager.critical_damage

	var snapshot: Dictionary = ProgressSync.collect()
	_check(snapshot["Resources"].has("critical_damage"), "критический урон попадает в облачный прогресс")
	_check(int(snapshot["Resources"]["critical_damage"]) == DataManager.critical_damage,
		"в облако уходит текущий критический урон")

	var from_cloud: Dictionary = saved_data.duplicate(true)
	from_cloud["Resources"] = {
		"money": 4321, "diamond": 77, "token": 5, "critical_damage": 260}
	var applied: bool = ProgressSync.apply_progress(from_cloud)
	_check(applied, "прогресс из облака применяется")
	_check(DataManager.data_diamond == 77, "алмазы из облака подхватились")
	_check(DataManager.critical_damage == 260, "критический урон из облака подхватился")

	# возвращаем как было, чтобы не влиять на остальные проверки
	var restore: Dictionary = saved_data.duplicate(true)
	restore["Resources"] = {
		"money": saved_money, "diamond": saved_diamond, "critical_damage": saved_crit}
	DataManager.apply_external_progress(restore)

func _test_merge_wallet_fields() -> void:
	print("[wallet fields]")
	var local: Dictionary = {"Resources": {"money": 900, "diamond": 10}, "Turrets": {}}
	var cloud: Dictionary = {
		"Resources": {"money": 100, "diamond": 50, "critical_damage": 250}, "Turrets": {}}
	var merged: Dictionary = ProgressSync.merge_progress(local, cloud, 100, 500)
	_check(int(merged["Resources"]["critical_damage"]) == 250,
		"поле, которого нет локально, приходит из облака")

func _test_wallet_trust_rule() -> void:
	print("[wallet trust]")
	var saved_wallet: Dictionary = ProgressSync.pushed_wallet
	ProgressSync.pushed_wallet = {}
	_check(not ProgressSync.wallet_has_local_changes({"money": 500}),
		"без прошлой выгрузки локальная валюта не считается изменённой")
	ProgressSync.pushed_wallet = {"money": 500, "diamond": 3}
	_check(not ProgressSync.wallet_has_local_changes({"money": 500, "diamond": 3}),
		"та же валюта, что в облаке — берём облачные числа")
	_check(ProgressSync.wallet_has_local_changes({"money": 900, "diamond": 3}),
		"заработанная локально валюта не перекрывается облаком")
	ProgressSync.pushed_wallet = saved_wallet
