extends SceneTree
## Flow-регрессия входной синхронизации без сети и без реальных save-файлов.

func _init() -> void:
	_run.call_deferred()

func _payload(money: int) -> Dictionary:
	return {"Resources": {"money": money, "diamond": maxi(1, money / 10)}}

func _server(payload: Dictionary, stamp: int, revision: int = 1) -> Dictionary:
	return {"ok": true, "data": {"payload": payload, "revision": revision, "updated_at": stamp}}

func _fs(payload: Dictionary, stamp: int) -> Dictionary:
	return {"ok": true, "payload": payload, "updated_at": stamp}

func _check(condition: bool, message: String) -> bool:
	if not condition:
		print("PROBE FAIL: ", message)
	return condition

func _run() -> void:
	await process_frame
	await process_frame
	var sync_script: Script = load("res://Tests/sync_flow_fake.gd")
	if sync_script == null:
		print("PROBE FAIL: cannot load sync flow fake")
		quit(1)
		return
	var sync = sync_script.new()
	root.add_child(sync)
	var fake_api := Node.new()
	sync.fake_api = fake_api
	var ok := true

	# Firebase новее сервера, локальный снимок уже равен Firebase.
	# Несмотря на одинаковую сигнатуру, серверный push не должен пропуститься.
	sync.local_payload = _payload(200)
	sync.fake_server_reply = _server(_payload(100), 100, 1)
	sync.fake_fs_state = _fs(_payload(200), 200)
	sync.push_calls = 0
	await sync.pull_and_merge()
	ok = _check(sync.push_calls == 1, "firebase_newer: push not called") and ok
	ok = _check(sync.push_signature_at_call.is_empty(), "firebase_newer: signature suppressed server push") and ok
	ok = _check(int(sync.applied_payload.get("Resources", {}).get("money", 0)) == 200, "firebase_newer: wrong snapshot") and ok

	# Сервер новее Firebase: push нужен только для доталкивания Firebase,
	# сигнатура серверного снимка должна остаться для fs-only ветки.
	sync.local_payload = _payload(200)
	sync.fake_server_reply = _server(_payload(200), 300, 2)
	sync.fake_fs_state = _fs(_payload(100), 100)
	sync.push_calls = 0
	await sync.pull_and_merge()
	ok = _check(sync.push_calls == 1, "server_newer: firebase catch-up not scheduled") and ok
	ok = _check(not sync.push_signature_at_call.is_empty(), "server_newer: server signature was incorrectly cleared") and ok
	ok = _check(bool(sync.fs_push_pending), "server_newer: fs_push_pending not set") and ok

	# Одинаковые снимки не должны вызывать push.
	sync.local_payload = _payload(100)
	sync.fake_server_reply = _server(_payload(100), 100, 1)
	sync.fake_fs_state = _fs(_payload(100), 100)
	sync.push_calls = 0
	await sync.pull_and_merge()
	ok = _check(sync.push_calls == 0, "same_snapshot: unexpected push") and ok

	# Оба канала недоступны: локальный снимок защищён, push не выполняется.
	sync.local_payload = _payload(100)
	sync.fake_server_reply = {"ok": false, "error": "network_error_test"}
	sync.fake_fs_state = {"ok": false}
	sync.push_calls = 0
	await sync.pull_and_merge()
	ok = _check(sync.push_calls == 0, "both_down: push must not overwrite unverified cloud") and ok
	ok = _check(bool(sync.cloud_read_blocked), "both_down: cloud_read_blocked not set") and ok
	ok = _check(int(sync.local_payload.get("Resources", {}).get("money", 0)) == 100, "both_down: local save changed") and ok

	# Обычный вход с расхождением: диалог вызывается каждый раз.
	sync.local_payload = _payload(100)
	sync.fake_server_reply = _server(_payload(200), 200, 1)
	sync.fake_fs_state = _fs(_payload(200), 200)
	sync.next_source = "cloud"
	sync.ask_calls = 0
	sync.push_calls = 0
	await sync.begin_account_sync()
	ok = _check(sync.ask_calls == 1, "dialog:first login not shown") and ok
	sync.local_payload = _payload(100)
	await sync.begin_account_sync()
	ok = _check(sync.ask_calls == 2, "dialog:second login not shown") and ok

	# В UI-ветке Firebase новее сервера при совпавшем локальном снимке:
	# signature тоже обязан быть очищен для серверного push.
	sync.local_payload = _payload(200)
	sync.fake_server_reply = _server(_payload(100), 100, 1)
	sync.fake_fs_state = _fs(_payload(200), 200)
	sync.push_calls = 0
	await sync.begin_account_sync()
	ok = _check(sync.push_calls == 1, "ui firebase_newer: push not called") and ok
	ok = _check(sync.push_signature_at_call.is_empty(), "ui firebase_newer: signature suppressed server push") and ok

	# Числа из локального save и JSON облака могут иметь разные типы, но
	# представлять одно и то же значение. Окно в таком случае не нужно.
	var float_payload := _payload(100)
	float_payload["Resources"]["money"] = 100.0
	float_payload["Resources"]["diamond"] = 10.0
	ok = _check(not sync.should_ask_source(float_payload, _payload(100)), "numeric representation caused a false dialog") and ok

	# Диалог сравнивает видимую сводку, а не скрытые служебные поля JSON.
	# Одинаковые уровни/ресурсы не должны вызывать окно из-за Mastery,
	# Promotion или более высокой детали башни. При этом merge сохраняет
	# разные значения, а реальное расхождение ресурса по-прежнему спрашивает.
	var hidden_local := _payload(100)
	var hidden_cloud := _payload(100)
	hidden_local["Mastery"] = {"mastery_damage_tower_session": [123, 0]}
	hidden_local["Turrets"] = {"Turret_1T1": {"have": true, "level": 2, "cards": 5}}
	hidden_cloud["Turrets"] = {"Turret_1T1": {"have": true, "level": 1, "cards": 5}}
	hidden_local["Promotion"] = {"level": 4, "stars": 100}
	ok = _check(sync.summarize(hidden_local) == sync.summarize(hidden_cloud), "hidden test summaries differ") and ok
	ok = _check(not sync.should_ask_source(hidden_local, hidden_cloud), "hidden-only difference caused a dialog") and ok
	var visible_difference := hidden_cloud.duplicate(true)
	visible_difference["Resources"]["money"] = 101
	ok = _check(sync.should_ask_source(hidden_local, visible_difference), "visible resource difference was suppressed") and ok
	sync.local_payload = hidden_local
	sync.fake_server_reply = _server(hidden_cloud, 200, 1)
	sync.fake_fs_state = _fs(hidden_cloud, 200)
	sync.ask_calls = 0
	sync.push_calls = 0
	await sync.begin_account_sync()
	ok = _check(sync.ask_calls == 0, "hidden-only login showed source dialog") and ok
	ok = _check(int(sync.applied_payload.get("Mastery", {}).get("mastery_damage_tower_session", [0])[0]) == 123, "hidden mastery merge lost local value") and ok
	ok = _check(int(sync.applied_payload.get("Turrets", {}).get("Turret_1T1", {}).get("level", 0)) == 2, "hidden tower merge lost local value") and ok

	# Расхождение только в скинах/कосметике также не показывает диалог,
	# но инвентарь объединяется и не теряется при последующем push.
	var local_inventory := _payload(100)
	local_inventory["Skins"] = {"owned": {"Turret_2T1": ["skin_a"]}, "selected": {"Turret_2T1": "skin_a"}}
	local_inventory["Cosmetics"] = {"owned_frames": ["frame_a"], "equipped_frame": "frame_a"}
	var cloud_inventory := local_inventory.duplicate(true)
	cloud_inventory["Skins"]["owned"]["Turret_2T1"] = ["skin_b"]
	cloud_inventory["Skins"]["selected"]["Turret_2T1"] = "skin_b"
	cloud_inventory["Cosmetics"]["owned_frames"] = ["frame_b"]
	cloud_inventory["Cosmetics"]["equipped_frame"] = "frame_b"
	ok = _check(not sync.should_ask_source(local_inventory, cloud_inventory), "inventory-only difference caused a dialog") and ok
	sync.local_payload = local_inventory
	sync.fake_server_reply = _server(cloud_inventory, 200, 1)
	sync.fake_fs_state = _fs(cloud_inventory, 200)
	sync.ask_calls = 0
	sync.push_calls = 0
	await sync.begin_account_sync()
	ok = _check(sync.ask_calls == 0, "inventory-only login showed source dialog") and ok
	var applied_owned: Array = sync.applied_payload.get("Skins", {}).get("owned", {}).get("Turret_2T1", [])
	ok = _check(applied_owned.has("skin_a") and applied_owned.has("skin_b"), "inventory merge lost a skin") and ok
	var applied_frames: Array = sync.applied_payload.get("Cosmetics", {}).get("owned_frames", [])
	ok = _check(applied_frames.has("frame_a") and applied_frames.has("frame_b"), "inventory merge lost a cosmetic") and ok
	ok = _check(sync.push_calls == 1, "merged inventory was not scheduled for push") and ok

	sync.fake_api = null
	sync.queue_free()
	fake_api.free()
	await process_frame
	if not ok:
		quit(1)
		return
	print("SYNC_FLOW OK firebase_newer=1 server_newer=1 same_snapshot=1 both_down=1 dialog_every_login=1 ui_force_push=1 normalized_numbers=1 hidden_summary_no_dialog=1 hidden_merge_preserved=1 visible_difference_dialog=1 hidden_inventory_no_dialog=1 hidden_inventory_merged=1")
	quit(0)
