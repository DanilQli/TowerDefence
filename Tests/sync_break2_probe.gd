extends SceneTree
## Вторая враждебная проба (продолжение sync_break_probe): стартовые пути
## и враждебные состояния вокруг новой модели синхронизации.
## A) Битый progress_sync.json: загрузка меты не должна ронять старт.
## B) Мусорные документы Firestore: чтение не падает, флаги не врут, FULL лечит.
## C) Хаос входной сверки: пустой uid, null-api, пустой/мусорный выбор источника,
##    сервер-мусор без снимка при мёртвом Firebase.
## D) Враждебный user_data авторизации: типы uid/is_anonymous/displayName.
## E) Пауза дерева: _process живого ProgressSync (PROCESS_MODE_ALWAYS).
## F) Диалог/сводки на мусорных типах.
## Запуск: godot --headless --path . -s Tests/sync_break2_probe.gd


class HostileApi:
	extends Node
	var save_reply: Dictionary = {"ok": true, "revision": 1, "updated_at": 100, "stored_keys": ["Resources", "Skins", "Cosmetics"]}
	var load_reply: Dictionary = {"ok": true, "data": {"payload": {}, "revision": 0, "updated_at": 0}}
	var save_calls: int = 0
	var load_calls: int = 0

	func has_account() -> bool:
		return true

	func call_api(path: String, payload: Dictionary = {}, _timeout_s: float = 15.0) -> Dictionary:
		if path == "/api/progress/save":
			save_calls += 1
			return save_reply
		load_calls += 1
		return load_reply


class BadDoc:
	extends RefCounted
	var fields: Dictionary = {}

	func get_value(key: String) -> Variant:
		return fields.get(key, null)


class HostileCollection:
	extends RefCounted
	var stored: Dictionary = {}
	var fail_read: bool = false
	var read_error: Variant = {}
	var fail_update: bool = false
	var use_raw: bool = false
	var raw_document: Variant = null
	var read_calls: int = 0
	var add_calls: int = 0
	var update_calls: int = 0
	var documents: Array[Node] = []

	func write_calls() -> int:
		return add_calls + update_calls

	func _document() -> Variant:
		var fields := {}
		for key in stored:
			fields[key] = Utilities.to_firebase_type(stored[key])
		var doc_script: Script = load("res://addons/godot-firebase/firestore/firestore_document.gd")
		var document = doc_script.new({"fields": fields, "name": "projects/audit/databases/(default)/documents/users/audit_uid"})
		if document is Node:
			documents.append(document)
		return document

	func get_doc_with_error(_document_id: String, _from_cache: bool = false, _is_listener: bool = false) -> Dictionary:
		read_calls += 1
		await Engine.get_main_loop().process_frame
		if use_raw:
			return {"document": raw_document, "error": {}}
		if fail_read:
			return {"document": null, "error": read_error}
		if stored.is_empty():
			return {"document": null, "error": {"code": 404, "status": "NOT_FOUND"}}
		return {"document": _document(), "error": {}}

	func get_doc(document_id: String, from_cache: bool = false, is_listener: bool = false) -> Variant:
		var response: Dictionary = await get_doc_with_error(document_id, from_cache, is_listener)
		return response.get("document", null)

	func add(_document_id: String, data: Dictionary = {}) -> Variant:
		add_calls += 1
		await Engine.get_main_loop().process_frame
		if not stored.is_empty():
			return null
		stored = data.duplicate(true)
		return {"name": "users/audit_uid"}

	func update(document) -> Variant:
		update_calls += 1
		if document is Node and not documents.has(document):
			documents.append(document)
		await Engine.get_main_loop().process_frame
		if fail_update or str(document.doc_name).is_empty():
			return null
		var plain := {}
		for key in document.keys():
			plain[key] = Utilities.from_firebase_type(document.document[key])
		stored = plain.duplicate(true)
		return {"name": "users/audit_uid"}

	func free_documents() -> void:
		for document in documents:
			if is_instance_valid(document):
				document.free()
		documents.clear()


class HostileFs:
	extends Node
	signal error(error_result)
	var col := HostileCollection.new()

	func collection(_path: String) -> HostileCollection:
		return col


var ok := true
var cases := 0
var asserts := 0


func _init() -> void:
	_run.call_deferred()


func _check(condition: bool, message: String) -> void:
	asserts += 1
	if not condition:
		ok = false
		print("PROBE FAIL: ", message)


func _case(label: String) -> void:
	cases += 1
	print("BREAK2_CASE ", label)


func _small(money: int = 123) -> Dictionary:
	return {"Resources": {"money": money, "diamond": 4}}


func _reset_fake(ps, api: HostileApi, fs: HostileFs) -> void:
	fs.col.free_documents()
	fs.col.stored = {}
	fs.col.fail_read = false
	fs.col.read_error = {}
	fs.col.fail_update = false
	fs.col.use_raw = false
	fs.col.raw_document = null
	fs.col.read_calls = 0
	fs.col.add_calls = 0
	fs.col.update_calls = 0
	api.save_reply = {"ok": true, "revision": 1, "updated_at": 100, "stored_keys": ["Resources", "Skins", "Cosmetics"]}
	api.load_reply = {"ok": true, "data": {"payload": {}, "revision": 0, "updated_at": 0}}
	api.save_calls = 0
	api.load_calls = 0
	ps.fake_api = api
	ps.fake_fs = fs
	ps.fake_uid = "audit_uid"
	ps.manual_meta.clear()
	ps._manual_upload_meta_uid = ""
	ps.local_payload = _small()
	ps.reset_for_account()
	ps.cloud_read_blocked = false
	ps.fs_push_pending = false
	ps._last_pushed_signature = ""
	ps.last_cloud_revision = 0
	ps.last_cloud_ts = 0
	ps.local_updated_at = 0
	ps._dirty = false
	ps._debounce_left = 300.0
	ps._busy = false
	ps._applying = false
	ps.ask_enabled = false
	ps.next_source = "cloud"
	ps.ask_calls = 0
	ps.set_process(false)


func _write_meta_text(text: String) -> void:
	AS.ensure_dir()
	var f := FileAccess.open(AS.path_for("progress_sync.json"), FileAccess.WRITE)
	if f != null:
		f.store_string(text)
		f.close()


var AS: Script = null
var PS_SCRIPT: Script = null


func _run() -> void:
	await process_frame
	await process_frame
	# Runtime-load (не preload): компиляция ProgressSync до регистрации
	# автолоадов роняет ложный SCRIPT ERROR про FirebaseHelper.
	AS = load("res://Systems/AccountStorage.gd")
	PS_SCRIPT = load("res://Systems/ProgressSync.gd")

	# ---------------------------------------------------------------- A: meta
	_case("meta_corruption")
	var meta_variants: Array = [
		# [текст файла, ожидаемая revision, fs_pending, dirty-инференция в _ready]
		[JSON.stringify({"updated_at": 100, "cloud_ts": 50, "revision": 5, "fs_pending": true}), 5, true, true],
		[JSON.stringify({"updated_at": 100, "cloud_ts": 50, "revision": [1, 2], "fs_pending": false}), 0, false, false],
		[JSON.stringify({"updated_at": "x", "cloud_ts": {"a": 1}, "revision": {"a": 1}, "fs_pending": [1]}), 0, false, false],
		# cloud_ts=9999999999999999999: JSON-парсер переполняет int в минус — грязная
	# инференция обязана сработать (попытку отправки защитит CAS сервера).
	[JSON.stringify({"updated_at": -5, "cloud_ts": 9999999999999999999, "revision": 3.9, "fs_pending": 1}), 3, true, true],
		[JSON.stringify({"updated_at": 100, "cloud_ts": 50, "revision": "7", "fs_pending": "true"}), 7, true, true],
		["not json {{{", 0, false, false],
		["[1,2,3]", 0, false, false],
		["12345", 0, false, false],
		["", 0, false, false],
	]
	for v in meta_variants:
		var variant: Array = v
		_write_meta_text(str(variant[0]))
		var inst = PS_SCRIPT.new()
		root.add_child(inst)
		await process_frame
		_check(int(inst.last_cloud_revision) == int(variant[1]), "meta: revision ожидалась %s, получено %s (текст: %s)" % [str(variant[1]), str(inst.last_cloud_revision), str(variant[0]).left(40)])
		_check(bool(inst.fs_push_pending) == bool(variant[2]), "meta: fs_pending ожидался %s (текст: %s)" % [str(variant[2]), str(variant[0]).left(40)])
		_check(bool(inst._dirty) == bool(variant[3]), "meta: dirty-инференция ожидалась %s (текст: %s)" % [str(variant[3]), str(variant[0]).left(40)])
		inst.queue_free()
		await process_frame

	# ------------------------------------------------------- B: мусорный Firestore
	var fake_script: Script = load("res://Tests/sync_edge_fake.gd")
	if fake_script == null:
		print("PROBE FAIL: cannot load sync fake")
		quit(1)
		return
	var ps = fake_script.new()
	root.add_child(ps)
	var api := HostileApi.new()
	var fs := HostileFs.new()
	root.add_child(api)
	root.add_child(fs)

	_case("garbage_fs_documents")
	var bad_docs: Array = [
		{"progress": "not json", "progress_updated_at": 100},
		{"progress": "[1,2,3]", "progress_updated_at": 100},
		{"progress": JSON.stringify({"Resources": "junk"}), "progress_updated_at": "oops"},
		{"progress": 999, "progress_updated_at": [1, 2]},
		{"progress": JSON.stringify(_small(42)), "progress_updated_at": -7},
		{"progress": JSON.stringify(_small(42)), "progress_updated_at": 3.9},
		{},
	]
	for fields_v in bad_docs:
		_reset_fake(ps, api, fs)
		var doc := BadDoc.new()
		doc.fields = (fields_v as Dictionary).duplicate(true)
		fs.col.use_raw = true
		fs.col.raw_document = doc
		var st: Dictionary = await ps._fs_load_state("audit_uid")
		_check(st is Dictionary and bool(st.get("ok", false)), "garbage doc %s: must confirm cloud" % str(fields_v).left(40))
		_check(bool(ps._fs_read_verified), "garbage doc %s: verified flag must be set on real doc" % str(fields_v).left(40))
		if typeof((fields_v as Dictionary).get("progress_updated_at")) == TYPE_FLOAT:
			_check(int(st.get("updated_at", -999)) == 3, "garbage doc: float ts 3.9 must truncate to 3")
	# Документ без get_value: НЕ подтверждённое отсутствие, ok=false.
	_reset_fake(ps, api, fs)
	fs.col.use_raw = true
	fs.col.raw_document = RefCounted.new()
	var st_novalue: Dictionary = await ps._fs_load_state("audit_uid")
	_check(not bool(st_novalue.get("ok", true)), "doc without get_value: must not confirm cloud")
	_check(not bool(ps._fs_read_verified), "doc without get_value: verified must stay false")
	# 404 строковым/вложенным кодом ошибки.
	for err in [{"code": "404"}, {"error": {"code": 404}}, {"error": {"status": "NOT_FOUND"}}]:
		_reset_fake(ps, api, fs)
		fs.col.fail_read = true
		fs.col.read_error = err
		var st404: Dictionary = await ps._fs_load_state("audit_uid")
		_check(bool(st404.get("ok", false)) and not bool(st404.get("exists", true)), "404 variant %s must be confirmed-missing" % str(err))
	# После мусорного документа полная запись лечит хранилище.
	_reset_fake(ps, api, fs)
	fs.col.use_raw = true
	var bad2 := BadDoc.new()
	bad2.fields = {"progress": 999, "progress_updated_at": "oops"}
	fs.col.raw_document = bad2
	await ps.push_progress_full()
	fs.col.use_raw = false
	fs.col.stored = {"uid": "audit_uid", "nickname": "Audit"}
	_reset_fake_keep_fs(ps, api, fs)
	var sent_b: int = int(ps.fs_pushes_sent)
	await ps.push_progress_full()
	_check(int(ps.fs_pushes_sent) == sent_b + 1, "garbage doc heal: FULL write must succeed")
	var prog_b: Variant = JSON.parse_string(str(fs.col.stored.get("progress", "")))
	_check(prog_b is Dictionary and (prog_b as Dictionary).has("Resources"), "garbage doc heal: stored progress must be valid")

	# ------------------------------------------------------- C: хаос входной сверки
	_case("login_chaos")
	_reset_fake(ps, api, fs)
	ps.fake_uid = ""
	await ps.begin_account_sync()
	_check(api.save_calls == 0, "login empty uid: no save allowed")
	_reset_fake(ps, api, fs)
	ps.fake_api = null
	await ps.begin_account_sync()
	await ps.pull_and_merge()
	_check(true, "login null api: must return without crash")
	_reset_fake(ps, api, fs)
	ps.local_payload = _small(100)
	api.load_reply = {"ok": true, "data": {"payload": _small(200), "revision": 1, "updated_at": 200}}
	fs.col.stored = {"uid": "audit_uid", "progress": JSON.stringify(_small(200)), "progress_updated_at": 200}
	ps.ask_enabled = true
	ps.next_source = ""
	ps.ask_calls = 0
	await ps.begin_account_sync()
	_check(ps.ask_calls == 1, "login empty source: dialog must be asked once")
	_check(int(ps.local_payload.get("Resources", {}).get("money", 0)) == 100, "login empty source: local must stay untouched")
	_check(api.save_calls == 0, "login empty source: no save allowed")
	_reset_fake(ps, api, fs)
	ps.local_payload = _small(100)
	api.load_reply = {"ok": true, "data": {"payload": _small(200), "revision": 1, "updated_at": 200}}
	fs.col.stored = {"uid": "audit_uid", "progress": JSON.stringify(_small(200)), "progress_updated_at": 200}
	ps.ask_enabled = true
	ps.next_source = "banana"
	await ps.begin_account_sync()
	_check(int(ps.local_payload.get("Resources", {}).get("money", 0)) == 100, "login garbage source: local choice branch expected")
	_check(api.save_calls == 1, "login garbage source: FULL push of local expected, saves=%d" % api.save_calls)
	# FULL-push из impl — fire-and-forget: ждём его завершения, иначе следующий
	# _reset_fake освободит temp-документ посреди update() фейка.
	var waited_c4 := 0.0
	while bool(ps._busy) and waited_c4 < 3.0:
		await create_timer(0.05).timeout
		waited_c4 += 0.05
	_reset_fake(ps, api, fs)
	ps.local_payload = _small(100)
	api.load_reply = {"ok": true, "data": {"payload": {}, "revision": 3, "updated_at": 300}}
	fs.col.fail_read = true
	fs.col.read_error = {}
	await ps.pull_and_merge()
	_check(bool(ps.cloud_read_blocked), "server garbage rev>0 empty payload: must block")
	_check(int(ps.local_payload.get("Resources", {}).get("money", 0)) == 100, "server garbage: local must stay untouched")
	_check(api.save_calls == 0, "server garbage: no save allowed")

	# ------------------------------------------------------- D: враждебный user_data
	_case("auth_hostile_userdata")
	var auth_script: Script = load("res://Tests/auth_sync_trigger_fake.gd")
	var auth_cases: Array = [
		[{}, true, true, ""],
		[{"uid": "", "is_anonymous": "false"}, true, false, ""],
		[{"uid": "", "is_anonymous": 1}, true, true, ""],
		[{"uid": "", "is_anonymous": 0}, true, false, ""],
		[{"localid": 12345, "email": "a@b.c", "displayName": "P"}, true, false, "12345"],
		[{"uid": "", "displayName": ["x"], "email": 42, "federatedid": 7}, true, false, ""],
	]
	for ac in auth_cases:
		var acase: Array = ac
		var inst2 = auth_script.new()
		inst2.checks.clear()
		inst2._on_auth_success(acase[0])
		_check(bool(inst2.is_authenticated), "auth hostile %s: must authenticate" % str(acase[0]).left(40))
		_check(bool(inst2.is_guest) == bool(acase[2]), "auth hostile %s: is_guest ожидался %s, получено %s" % [str(acase[0]).left(40), str(acase[2]), str(inst2.is_guest)])
		_check(str(inst2.get_current_uid()) == str(acase[3]), "auth hostile %s: uid ожидался '%s', получено '%s'" % [str(acase[0]).left(40), str(acase[3]), inst2.get_current_uid()])
		_check(inst2.checks.size() == 1 and bool(inst2.checks[0]) == bool(acase[1]), "auth hostile %s: check_cloud flag" % str(acase[0]).left(40))
		_check(inst2.get_current_nickname() is String, "auth hostile %s: nickname must be String" % str(acase[0]).left(40))
		inst2.free()
		await process_frame
	var inst3 = auth_script.new()
	inst3.checks.clear()
	inst3._on_auth_success({"uid": ""}, false)
	_check(inst3.checks.size() == 1 and not bool(inst3.checks[0]), "auth hostile explicit false: check_cloud must propagate false")
	inst3.free()

	# ------------------------------------------------------- E: пауза дерева
	_case("paused_process_mode")
	var rps: Node = root.get_node_or_null("ProgressSync")
	_check(rps != null, "paused: real ProgressSync autoload missing")
	if rps != null:
		rps._last_push_result = {}
		paused = true
		rps.mark_dirty()
		await create_timer(0.6).timeout
		var last_res: Dictionary = rps._last_push_result
		paused = false
		_check(str(last_res.get("error", "")) == "no_account", "paused: _process must run while paused (PROCESS_MODE_ALWAYS), last=%s" % str(last_res))
		rps._dirty = false

	# ------------------------------------------------------- F: диалог и сводки
	_case("dialog_summarize_hostile")
	var dialog_script: Script = load("res://Systems/ProgressSourceDialog.gd")
	var dialog = dialog_script.new()
	var hostile_summary := {
		"levels": "many", "stars": -3, "towers": null, "spells": [1],
		"glory": {"x": 1}, "has_resources": "yes", "money": "lots",
		"diamonds": null, "tokens": [9], "critical_damage": "42",
	}
	var text_f: String = dialog._summary_text(hostile_summary)
	_check(not text_f.is_empty(), "dialog hostile summary: must produce text")
	dialog.free()
	var hostile_payload := {
		"Resources": "junk",
		"LevelOption": {"level": "junk", "stars": [1, "x", null, {}]},
		"Turrets": [1, 2],
		"Mastery": "junk",
	}
	var sum_f: Dictionary = ps.summarize(hostile_payload)
	_check(sum_f is Dictionary, "summarize hostile: must return Dictionary")
	var ask_f: bool = ps.should_ask_source(hostile_payload, _small(1))
	_check(ask_f is bool, "should_ask_source hostile: must return bool")

	fs.col.free_documents()
	ps.queue_free()
	fs.queue_free()
	api.queue_free()
	await process_frame
	print("SYNC_BREAK2 cases=", cases, " asserts=", asserts, " ok=", ok)
	if not ok:
		quit(1)
		return
	print("SYNC_BREAK2 OK cases=%d asserts=%d meta_safe=1 fs_garbage=1 login_chaos=1 auth_hostile=1 paused_process=1 dialog_hostile=1" % [cases, asserts])
	quit(0)


func _reset_fake_keep_fs(ps, api: HostileApi, fs: HostileFs) -> void:
	# Сброс состояния push без очистки хранилища коллекции (кейс лечения FS).
	api.save_calls = 0
	api.load_calls = 0
	ps.fake_api = api
	ps.fake_fs = fs
	ps.fake_uid = "audit_uid"
	ps.local_payload = _small()
	ps.reset_for_account()
	ps.cloud_read_blocked = false
	ps.fs_push_pending = false
	ps._last_pushed_signature = ""
	ps.last_cloud_revision = 0
	ps.last_cloud_ts = 0
	ps.local_updated_at = 0
	ps._dirty = false
	ps._debounce_left = 300.0
	ps._busy = false
	ps._applying = false
	ps.set_process(false)
