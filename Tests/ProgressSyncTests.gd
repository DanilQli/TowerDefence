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
	_test_cloud_payload_covers_all_progress()
	_test_progress_score_and_summary()
	_test_snapshot_replaces_local()
	await _test_guest_slot_is_offered()
	_test_should_ask_source()
	_test_account_switch_anticheat()
	_test_guest_slot_removed_after_migration()
	_test_sync_on_every_launch()
	await _test_source_dialog()
	await _test_source_dialog_fits()
	_test_cloud_round_trip()
	await _test_ui_error_notice()
	_test_promotion_thresholds()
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


## В облако должно уезжать всё сохранение, кроме настроек устройства.
func _test_cloud_payload_covers_all_progress() -> void:
	print("[cloud payload]")
	BadgeSeen.mark_tower_seen(0, {"have": false, "level": 0, "cards": 0, "ability": [false, false, false]})
	var payload: Dictionary = ProgressSync.collect()
	_check(payload.has("BadgeSeen"), "отметки «просмотрено» уезжают в облако")
	for key in ["Turrets", "Spells", "LevelOption", "Promotion", "PathOfGlory",
			"Mastery", "Skins", "Tasks", "DailyGifts", "DiamondRewards", "Shop", "Cosmetics"]:
		_check(payload.has(key), "в облачный снимок входит %s" % key)
	_check(not payload.has("Settings") and not payload.has("SettingsGame"),
		"настройки устройства в облако не уезжают")
	var data_keys: Array = (DataManager.data as Dictionary).keys()
	var missing: Array = []
	for key in data_keys:
		if not payload.has(key) and not ProgressSync.DEVICE_ONLY_KEYS.has(str(key)):
			missing.append(key)
	_check(missing.is_empty(), "нет полей прогресса, которые не попадают в облако (%s)" % str(missing))
	BadgeSeen.clear()

func _test_progress_score_and_summary() -> void:
	print("[score]")
	var weak: Dictionary = {
		"LevelOption": {"level": [true, false, false], "stars": [1, 0, 0]},
		"Resources": {"money": 100},
	}
	var strong: Dictionary = {
		"LevelOption": {"level": [true, true, true, true], "stars": [3, 2, 3, 1]},
		"Resources": {"money": 4000},
		"PathOfGlory": {"level": 4},
	}
	_check(ProgressSync.progress_score(strong) > ProgressSync.progress_score(weak),
		"более пройденный прогресс имеет больший вес")
	_check(ProgressSync.progress_score({}) <= 0, "пустой снимок весит 0")
	var summary: Dictionary = ProgressSync.summarize(strong)
	_check(int(summary.get("levels", 0)) == 4, "в сводке верное число уровней кампании")
	_check(int(summary.get("stars", 0)) == 9, "в сводке верная сумма звёзд")
	_check(int(summary.get("coins", 0)) == 4000, "в сводке верные монеты")
	_check(int(summary.get("glory", 0)) == 4, "в сводке верный уровень славы")

## «Загрузить из облака» = полная замена: локальные числа не переживают загрузку.
func _test_snapshot_replaces_local() -> void:
	print("[snapshot]")
	var saved_money: int = DataManager.data_money
	var saved_diamond: int = DataManager.data_diamond
	var saved_language: String = str(DataManager.data.get("SettingsGame", {}).get("language", ""))
	DataManager.data_money = 9999
	DataManager.data_diamond = 42
	var first_tower: String = "Turret_1T1"
	var cloud: Dictionary = {
		"Resources": {"money": 100, "diamond": 7, "token": 2, "critical_damage": 150},
		"Turrets": {first_tower: {"have": false, "level": 0, "cards": 0, "activity": false,
			"ability": [false, false, false], "mastery_lvl": 0, "mastery_xp": 0}},
		"LevelOption": {"level": [true, false], "stars": [3, 0]},
	}
	var applied: bool = ProgressSync.apply_snapshot(cloud, 12345)
	_check(applied, "снимок из облака применяется")
	_check(DataManager.data_money == 100, "монеты взяты из облака, а не локальные 9999")
	_check(DataManager.data_diamond == 7, "алмазы взяты из облака")
	_check(DataManager.critical_damage == 150, "критический урон взят из облака")
	var tower: Dictionary = DataManager.tower_data.get(first_tower, {})
	_check(not bool(tower.get("have", true)), "состояние башен полностью заменено облачным")
	_check(ProgressSync.last_cloud_ts == 12345, "метка облака сохранена")
	var language_after: String = str(DataManager.data.get("SettingsGame", {}).get("language", ""))
	_check(language_after == saved_language, "язык устройства не сбросился загрузкой из облака")
	_check(not DataManager.data.has("Settings") or typeof(DataManager.data["Settings"]) == TYPE_DICTIONARY,
		"настройки сложности остаются валидными")
	# возвращаем состояние теста
	DataManager.data_money = saved_money
	DataManager.data_diamond = saved_diamond
	DataManager.write_file()

## Гостевой прогресс (игра без регистрации) предлагается к переносу в аккаунт.
func _test_guest_slot_is_offered() -> void:
	print("[guest slot]")
	# Тест про «пустой слот аккаунта»: подменяем текущий снимок пустым, иначе у
	# настоящего сохранения вес больше, и гость справедливо не предлагается.
	var prev_account: Dictionary = ProgressSync.collect()
	var prev_stub: bool = ProgressSync._test_stub_account
	ProgressSync._test_stub_account = true
	var guest_payload: Dictionary = {
		"Resources": {"money": 5000, "diamond": 30, "token": 5, "critical_damage": 100},
		"LevelOption": {"level": [true, true, true, true, true], "stars": [3, 2, 3, 1, 2]},
		"Turrets": {},
	}
	ProgressSync.write_slot_payload(ProgressSync.GUEST_SLOT, guest_payload)
	var read_back: Dictionary = ProgressSync.read_slot_payload(ProgressSync.GUEST_SLOT)
	_check(int(read_back.get("Resources", {}).get("money", 0)) == 5000,
		"гостевой слот читается с диска")
	var best: Dictionary = ProgressSync.best_local_payload()
	_check(not best.is_empty(), "локальный кандидат найден")
	_check(str(best.get("slug", "")) == ProgressSync.GUEST_SLOT,
		"более богатый гостевой прогресс предлагается вместо пустого слота аккаунта")
	_check(ProgressSync.progress_score(best.get("payload", {})) > 0, "у гостевого прогресса есть вес")
	ProgressSync._remove_slot_file(ProgressSync.GUEST_SLOT)
	_check(ProgressSync.read_slot_payload(ProgressSync.GUEST_SLOT).is_empty(),
		"после переноса/выбора облака гостевой слот удаляется")
	ProgressSync._test_stub_account = prev_stub
	if not prev_account.is_empty():
		ProgressSync._test_account_override = prev_account
	await get_tree().process_frame

## Диалог выбора: две кнопки и корректный сигнал о выборе.
func _test_source_dialog() -> void:
	print("[source dialog]")
	var dialog = load("res://Systems/ProgressSourceDialog.gd").new()
	_check(dialog != null, "диалог выбора прогресса создаётся")
	if dialog == null:
		return
	dialog.setup({"levels": 3, "stars": 5, "coins": 120, "glory": 2},
		{"levels": 7, "stars": 9, "coins": 900, "glory": 4})
	add_child(dialog)
	await get_tree().process_frame
	var local_btn := dialog.find_child("LocalProgressButton", true, false) as Button
	var cloud_btn := dialog.find_child("CloudProgressButton", true, false) as Button
	_check(local_btn != null and cloud_btn != null, "в диалоге два варианта: устройство и облако")
	var local_text: String = _subtree_text(local_btn) if local_btn != null else ""
	var cloud_text: String = _subtree_text(cloud_btn) if cloud_btn != null else ""
	_check(local_text.contains(tr("KEY_PROGRESS_SOURCE_LOCAL")), "у локального варианта понятная подпись")
	_check(local_text.contains("120"), "у локального варианта видна сводка прогресса")
	_check(cloud_text.contains(tr("KEY_PROGRESS_SOURCE_CLOUD")), "у варианта из облака понятная подпись")
	_check(cloud_text.contains("900"), "у варианта из облака видна сводка прогресса")
	if cloud_btn != null:
		cloud_btn.pressed.emit()
	var chosen: String = dialog.chosen_source() if is_instance_valid(dialog) else "cloud"
	_check(chosen == "cloud", "нажатие «из облака» возвращает выбор cloud (%s)" % chosen)
	await get_tree().process_frame

func _subtree_text(node: Node) -> String:
	var out: String = ""
	if node is Label:
		out += (node as Label).text + " "
	if node is Button:
		out += (node as Button).text + " "
	for child in node.get_children():
		out += _subtree_text(child)
	return out


## Полный круг «сохранение → JSON в Firestore → обратно → в игру»: ни одно поле
## прогресса не должно потеряться или поменять тип.
func _test_cloud_round_trip() -> void:
	print("[round trip]")
	var saved_data: Dictionary = (DataManager.data as Dictionary).duplicate(true)
	var saved_money: int = DataManager.data_money
	var saved_diamond: int = DataManager.data_diamond
	var saved_token: int = DataManager.data_token
	var saved_crit: int = DataManager.critical_damage

	# Разные типы значений: bool, числа, строки, вложенные массивы и словари.
	DataManager.data_money = 4321
	DataManager.data_diamond = 87
	DataManager.data_token = 13
	DataManager.critical_damage = 275
	DataManager.data["Turrets"]["Turret_2T1"]["have"] = true
	DataManager.data["Turrets"]["Turret_2T1"]["level"] = 6
	DataManager.data["Turrets"]["Turret_2T1"]["cards"] = 42
	DataManager.data["Turrets"]["Turret_2T1"]["ability"] = [true, false, true]
	for i in range(SpellCatalog.UNLOCK_AFTER_CAMPAIGN_LEVEL + 1):
		DataManager.data["LevelOption"]["level"][i] = true
	DataManager.data["LevelOption"]["stars"][0] = 3
	DataManager.glory_level = 9
	DataManager.glory_progress = 640
	DataManager.data["Cosmetics"]["equipped_frame"] = "frame_gold"
	DataManager.data["Cosmetics"]["owned_titles"] = ["title_recruit", "title_veteran"]
	DataManager.data["Spells"]["items"]["spell_1"]["have"] = true
	DataManager.active_spell_id = "spell_1"
	BadgeSeen.mark_tower_seen(0, {"have": false, "level": 0, "cards": 0, "ability": [false, false, false]})

	var payload: Dictionary = ProgressSync.collect()
	var encoded: String = ProgressSync.encode_payload(payload)
	_check(not encoded.is_empty(), "прогресс кодируется в строку для Firestore")
	_check(encoded.length() < 1024 * 1024,
		"размер облачного документа меньше лимита Firestore (%d байт)" % encoded.length())
	var decoded: Dictionary = ProgressSync.decode_payload(encoded)
	_check(_same_payload(payload, decoded), "после круга JSON→разбор все поля совпадают")
	_check(int(decoded.get("Resources", {}).get("money", 0)) == 4321, "монеты пережили круг")
	_check(int(decoded.get("Turrets", {}).get("Turret_2T1", {}).get("cards", 0)) == 42,
		"карты башни пережили круг")
	_check(decoded.get("Turrets", {}).get("Turret_2T1", {}).get("ability") == [true, false, true],
		"способности башни пережили круг (bool-массив)")
	_check(int(decoded.get("LevelOption", {}).get("stars", [])[0]) == 3, "звёзды кампании пережили круг")
	_check(str(decoded.get("Cosmetics", {}).get("equipped_frame", "")) == "frame_gold",
		"косметика пережила круг")
	_check(decoded.get("BadgeSeen", {}).get("towers", {}).has("Turret_1T1"),
		"отметки арсенала пережили круг")
	# Старый формат облака (вложенная карта) тоже должен читаться.
	var legacy: Dictionary = ProgressSync.decode_payload(payload)
	_check(_same_payload(payload, legacy), "старый формат облака (вложенная карта) тоже читается")

	# Применяем то, что «вернулось из облака», и проверяем рантайм.
	ProgressSync.apply_snapshot(decoded, 777)
	_check(DataManager.data_money == 4321, "после загрузки из облака монеты в рантайме")
	_check(DataManager.data_diamond == 87 and DataManager.data_token == 13,
		"после загрузки из облака алмазы и жетоны в рантайме")
	_check(DataManager.critical_damage == 275, "после загрузки из облака критический урон")
	_check(int(DataManager.tower_data.get("Turret_2T1", {}).get("level", -1)) == 6,
		"после загрузки из облака уровень башни в рантайме")
	_check(int(DataManager.glory_level) == 9, "после загрузки из облака уровень славы в рантайме")
	_check(str(DataManager.active_spell_id) == "spell_1", "после загрузки из облака активное заклинание")
	_check(BadgeSeen.is_tower_seen(0, {"have": false, "level": 0, "cards": 0, "ability": [false, false, false]}),
		"после загрузки из облака отметки арсенала на месте")
	var second: Dictionary = ProgressSync.collect()
	_check(int(second.get("Resources", {}).get("money", 0)) == 4321,
		"повторное сохранение после загрузки из облака не теряет монеты")

	# Страховка на случай, если сохранение когда-нибудь перерастёт лимит Firestore.
	_check(not ProgressSync.is_payload_too_large(encoded), "обычный прогресс умещается в документ")
	_check(ProgressSync.is_payload_too_large("x".repeat(ProgressSync.MAX_CLOUD_PAYLOAD_CHARS + 1)),
		"слишком большой снимок распознаётся и не отправляется")

	# Возвращаем состояние теста.
	DataManager.apply_external_progress(saved_data)
	DataManager.data_money = saved_money
	DataManager.data_diamond = saved_diamond
	DataManager.data_token = saved_token
	DataManager.critical_damage = saved_crit
	BadgeSeen.clear()
	DataManager.write_file()

## Рекурсивное сравнение снимков: числа сравниваем по значению (JSON → int/float).
func _same_payload(a: Variant, b: Variant) -> bool:
	if typeof(a) in [TYPE_INT, TYPE_FLOAT] and typeof(b) in [TYPE_INT, TYPE_FLOAT]:
		return is_equal_approx(float(a), float(b))
	if typeof(a) != typeof(b):
		return false
	if typeof(a) == TYPE_DICTIONARY:
		var da: Dictionary = a
		var db: Dictionary = b
		if da.size() != db.size():
			return false
		for key in da.keys():
			if not db.has(key) or not _same_payload(da[key], db[key]):
				return false
		return true
	if typeof(a) == TYPE_ARRAY:
		var aa: Array = a
		var ab: Array = b
		if aa.size() != ab.size():
			return false
		for i in range(aa.size()):
			if not _same_payload(aa[i], ab[i]):
				return false
		return true
	return a == b


## Ошибка облака должна быть видна в интерфейсе, а не только в консоли.
func _test_ui_error_notice() -> void:
	print("[ui error]")
	var card: Control = UiError.build_card(tr("KEY_CLOUD_SAVE_ERROR_TITLE"),
		tr("KEY_CLOUD_SAVE_TOO_BIG") % 1200, UiError.KIND_ERROR)
	_check(card != null, "карточка ошибки собирается")
	if card == null:
		return
	var title := card.find_child("Title", true, false) as Label
	var body := card.find_child("Body", true, false) as Label
	var dismiss := card.find_child("Dismiss", true, false) as Button
	_check(title != null and title.text == tr("KEY_CLOUD_SAVE_ERROR_TITLE"),
		"в карточке есть заголовок «%s»" % tr("KEY_CLOUD_SAVE_ERROR_TITLE"))
	_check(body != null and body.text.contains("1200"), "в карточке есть текст причины с размером")
	_check(dismiss != null, "ошибку можно закрыть вручную")
	add_child(card)
	await get_tree().process_frame
	_check(card.is_inside_tree(), "карточка показывается в дереве интерфейса")
	card.queue_free()

	# Публичный вызов пишет сообщение и в лог, и в UI (в headless — только в лог).
	UiError.show_message(tr("KEY_CLOUD_SAVE_ERROR_TITLE"), "проверка", UiError.KIND_WARNING)
	_check(UiError.last_message().contains("проверка"), "последнее сообщение запоминается")
	var warning: Control = UiError.build_card("t", "b", UiError.KIND_WARNING)
	_check(warning != null, "карточка-предупреждение тоже собирается")
	warning.queue_free()

## Числа достижений усложнены: каждый порог ровно в два раза больше прежнего,
## уровни внутри достижения по-прежнему растут, а награды за уровень не изменились.
func _test_promotion_thresholds() -> void:
	var table: Array = GameConstants.NUMBER_LEVEL_PROMOTION
	_check(table.size() == GameConstants.NUMBER_PROMOTION, "порогов столько же, сколько достижений (%d)" % table.size())
	var bad_rows: Array = []
	var bad_order: Array = []
	var odd_values: Array = []
	for i in range(table.size()):
		var row: Array = table[i]
		if row.size() != GameConstants.NUMBER_MINI_PROMOTION:
			bad_rows.append(i)
			continue
		for k in range(row.size()):
			if int(row[k]) % 2 != 0:
				odd_values.append("%d/%d" % [i, k])
			if k > 0 and int(row[k]) <= int(row[k - 1]):
				bad_order.append("%d:%s" % [i, str(row)])
	_check(bad_rows.is_empty(), "у каждого достижения %d уровня (проблемы: %s)" % [GameConstants.NUMBER_MINI_PROMOTION, str(bad_rows)])
	_check(odd_values.is_empty(), "все пороги удвоены (нечётные: %s)" % str(odd_values))
	_check(bad_order.is_empty(), "внутри достижения пороги растут (нарушения: %s)" % str(bad_order))
	_check(table[0] == [6, 24, 110, 240, 2400], "первое достижение: 6 / 24 / 110 / 240 / 2400 (%s)" % str(table[0]))
	_check(int(table[0][0]) > 3, "стартовый порог стал больше прежних 3")
	var rewards_before: Array = GameConstants.NUMBER_EXPERIENCE_PROMOTION
	_check(rewards_before[0] == [10, 50, 100, 500, 1000], "награды за уровни не тронуты")


## Гость → регистрация: прогресс переносится в аккаунт, а гостевой файл на диске
## больше не нужен (иначе его снова предлагали бы как отдельный прогресс).
func _test_guest_slot_removed_after_migration() -> void:
	print("[guest migration]")
	# Сохраняем реальное сохранение ДО подмены: adopt_local_best применяет
	# гостевой снимок поверх слота, и после теста его нужно вернуть.
	var real_snapshot: Dictionary = ProgressSync.collect()
	var prev_stub2: bool = ProgressSync._test_stub_account
	ProgressSync._test_stub_account = true
	var guest_payload: Dictionary = {
		"Resources": {"money": 4321, "diamond": 21, "token": 3, "critical_damage": 100},
		"LevelOption": {"level": [true, true, true], "stars": [3, 3, 2]},
	}
	ProgressSync.write_slot_payload(ProgressSync.GUEST_SLOT, guest_payload)
	var best: Dictionary = ProgressSync.best_local_payload()
	_check(str(best.get("slug", "")) == ProgressSync.GUEST_SLOT, "гостевой прогресс выбран лучшим локальным")
	var applied: bool = ProgressSync.adopt_local_best(best)
	_check(applied, "гостевой прогресс переносится в слот аккаунта")
	_check(DataManager.data_money == 4321, "монеты гостя оказались в аккаунте")
	_check(ProgressSync.read_slot_payload(ProgressSync.GUEST_SLOT).is_empty(),
		"файл гостевого слота удалён после переноса")
	_check(not ProgressSync.adopt_local_best({}), "пустой перенос ничего не ломает")
	ProgressSync._test_stub_account = prev_stub2
	ProgressSync._test_account_override = {}
	if not real_snapshot.is_empty():
		DataManager.apply_progress_snapshot(real_snapshot)

## Выбор «локальный/облачный» должен предлагаться при каждом входе, в том числе
## когда сессия восстановлена при запуске (раньше сверка шла только при явном входе).
func _test_sync_on_every_launch() -> void:
	print("[sync on launch]")
	var auth = get_node_or_null("/root/AuthService")
	_check(auth != null, "AuthService доступен")
	if auth == null:
		return
	_check(auth.has_method("_refresh_profile_and_progress"),
		"при запуске с восстановленной сессией есть сверка профиля и прогресса")
	var text: String = ""
	var file := FileAccess.open("res://Systems/AuthService.gd", FileAccess.READ)
	if file != null:
		text = file.get_as_text()
		file.close()
	var restore_start: int = text.find("func _restore_plugin_session")
	var restore_end: int = text.find("\nfunc ", restore_start + 10)
	var restore_body: String = text.substr(restore_start, restore_end - restore_start) if restore_start >= 0 and restore_end > restore_start else ""
	_check(restore_body.contains("_refresh_profile_and_progress()"),
		"сверка вызывается из восстановления сессии (каждый запуск)")
	var progress = get_node_or_null("/root/ProgressSync")
	_check(progress != null, "ProgressSync доступен")
	if progress != null:
		_check(progress.has_method("adopt_local_best"), "перенос локального снимка без дублей файлов")


## Фото 1: на телефоне длинный заголовок переносится на две строки, и кнопка
## должна вырасти — иначе строка с прогрессом уезжает за её нижний край.
func _test_source_dialog_fits() -> void:
	print("[source dialog layout]")
	var dialog = load("res://Systems/ProgressSourceDialog.gd").new()
	dialog.setup({"levels": 14, "stars": 36, "coins": 357842, "glory": 10},
		{"levels": 14, "stars": 36, "coins": 357842, "glory": 10}, 1764000000)
	add_child(dialog)
	await get_tree().process_frame
	await get_tree().process_frame
	for button_name in ["LocalProgressButton", "CloudProgressButton"]:
		var button := dialog.find_child(button_name, true, false) as Button
		_check(button != null, "%s есть в диалоге" % button_name)
		if button == null:
			continue
		var summary := button.find_child("Summary", true, false) as Label
		_check(summary != null, "у %s есть строка прогресса" % button_name)
		if summary == null:
			continue
		var button_rect: Rect2 = button.get_global_rect()
		var summary_rect: Rect2 = summary.get_global_rect()
		_check(button.size.y >= 88.0, "%s достаточно высокая (%.0f px)" % [button_name, button.size.y])
		_check(summary_rect.end.y <= button_rect.end.y + 0.5,
			"строка прогресса не вылезает за кнопку (%s)" % button_name)
		_check(summary.text.contains("357"), "в строке прогресса видны монеты (%s)" % button_name)
	var cloud_button := dialog.find_child("CloudProgressButton", true, false) as Button
	if cloud_button != null:
		var cloud_summary := cloud_button.find_child("Summary", true, false) as Label
		if cloud_summary != null:
			_check(cloud_summary.text.contains("-"), "у облачного варианта видна дата сохранения")
	dialog.queue_free()
	await get_tree().process_frame
	await _check_dialog_on_phone_width()


## Тот же диалог в узком окне телефона: заголовок переносится на две строки,
## кнопка обязана вырасти, а строка прогресса — остаться внутри неё.
func _check_dialog_on_phone_width() -> void:
	var viewport := SubViewport.new()
	viewport.size = Vector2i(400, 860)
	add_child(viewport)
	await get_tree().process_frame
	var dialog = load("res://Systems/ProgressSourceDialog.gd").new()
	dialog.setup({"levels": 14, "stars": 36, "coins": 357842, "glory": 10}, {}, 0)
	viewport.add_child(dialog)
	await get_tree().process_frame
	await get_tree().process_frame
	var fits := true
	for button_name in ["LocalProgressButton", "CloudProgressButton"]:
		var button := dialog.find_child(button_name, true, false) as Button
		var summary := button.find_child("Summary", true, false) as Label if button != null else null
		if button == null or summary == null:
			fits = false
			continue
		if summary.get_global_rect().end.y > button.get_global_rect().end.y + 0.5:
			fits = false
	_check(fits, "на телефоне (400 px) текст не вылезает за кнопки")
	viewport.queue_free()
	await get_tree().process_frame


## Диалог выбора показываем только когда есть что выбирать.
func _test_should_ask_source() -> void:
	print("[ask source]")
	var local: Dictionary = {"Resources": {"money": 100, "diamond": 5}, "LevelOption": {"level": [true]}}
	var same: Dictionary = {"Resources": {"money": 100, "diamond": 5}, "LevelOption": {"level": [true]}}
	var other: Dictionary = {"Resources": {"money": 900, "diamond": 5}, "LevelOption": {"level": [true]}}
	_check(not ProgressSync.should_ask_source(local, same), "одинаковый прогресс — диалог не нужен")
	_check(ProgressSync.should_ask_source(local, other), "разный прогресс — диалог нужен")
	_check(not ProgressSync.should_ask_source({}, other), "нет локального сейва — берём облако без диалога")
	_check(not ProgressSync.should_ask_source(local, {}), "пустое облако — диалог не нужен")


## Античит: данные другого аккаунта нельзя предлагать как «локальный прогресс».
func _test_account_switch_anticheat() -> void:
	print("[account switch]")
	var previous: String = ProgressSync.read_last_account()
	ProgressSync.write_last_account("uid_account_one")
	_check(ProgressSync.is_account_switch("uid_account_two"), "после другого аккаунта — это смена аккаунта")
	_check(not ProgressSync.is_account_switch("uid_account_one"), "тот же аккаунт сменой не считается")
	ProgressSync.write_last_account("guest_123")
	_check(not ProgressSync.is_account_switch("uid_account_two"), "гость → регистрация не считается сменой")
	ProgressSync.write_last_account("")
	_check(ProgressSync.read_last_account() == ProgressSync.GUEST_SLOT, "пустой uid маркер не затирает")

	# Гостевой слот не должен попадать в кандидаты для чужого аккаунта.
	ProgressSync.write_slot_payload(ProgressSync.GUEST_SLOT, {
		"Resources": {"money": 7777, "diamond": 99, "token": 1, "critical_damage": 100},
		"LevelOption": {"level": [true, true, true, true, true], "stars": [3, 3, 3, 3, 3]},
	})
	# «Обычный вход» = слот аккаунта пуст (свежая установка), иначе честно
	# побеждает более богатое реальное сохранение.
	var prev_stub: bool = ProgressSync._test_stub_account
	ProgressSync._test_stub_account = true
	var with_guest: Dictionary = ProgressSync.best_local_payload(true)
	_check(str(with_guest.get("slug", "")) == ProgressSync.GUEST_SLOT, "гостевой прогресс виден при обычном входе")
	var without_guest: Dictionary = ProgressSync.best_local_payload(false)
	var guest_used: bool = str(without_guest.get("slug", "")) == ProgressSync.GUEST_SLOT
	_check(not guest_used, "после смены аккаунта гостевой слот не предлагается")
	if not without_guest.is_empty():
		_check(int(without_guest.get("payload", {}).get("Resources", {}).get("money", 0)) != 7777,
			"чужой прогресс не подставляется")
	ProgressSync._remove_slot_file(ProgressSync.GUEST_SLOT)
	ProgressSync._test_stub_account = prev_stub
	if previous.is_empty():
		DirAccess.remove_absolute(ProjectSettings.globalize_path(ProgressSync.LAST_ACCOUNT_FILE))
	else:
		ProgressSync.write_last_account(previous)
