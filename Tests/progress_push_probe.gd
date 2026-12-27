extends SceneTree
## Проба облачного сохранения прогресса (жалоба «карты/деньги/алмазы не
## сохраняются»): гостевая (анонимная) Firebase-сессия обязана пройти гейты
## ProgressSync._uid() / ApiClient.has_account() и реально отправить push на
## боевой шлюз. Раньше гость получал пустой токен, has_account() был false,
## и прогресс вообще не уходил с устройства.
## Токен в пробе фейковый: сервер ответит ошибкой проверки — важен факт
## сетевой границы (запрос ушёл и обработан), поэтому успех = рост
## cloud_push_failures ИЛИ pushes_sent.
## Запуск: godot --headless --path . -s Tests/progress_push_probe.gd

class FakePlugin:
	extends Node
	var auth: Dictionary = {}

# Firestore is not the subject of this probe. A small fake keeps the test from
# starting Firebase's anonymous-auth refresh timer; the HTTP API boundary below
# remains real.
class FakeCollection:
	extends RefCounted
	var stored: Dictionary = {}

	func update(document) -> Variant:
		await Engine.get_main_loop().process_frame
		return {"name": str(document.doc_name)}

	func add(_document_id: String, data: Dictionary = {}) -> Variant:
		await Engine.get_main_loop().process_frame
		stored = data.duplicate(true)
		return {"name": "users/probe_guest_progress_1"}

	func get_doc_with_error(_document_id: String, _from_cache: bool = false, _is_listener: bool = false) -> Dictionary:
		await Engine.get_main_loop().process_frame
		return {"document": null, "error": {"code": 404, "status": "NOT_FOUND"}}

class FakeFs:
	extends RefCounted
	var col := FakeCollection.new()

	func collection(_path: String) -> FakeCollection:
		return col

const _PUSH_WAIT := 60.0

func _init() -> void:
	_run.call_deferred()

func _run() -> void:
	await process_frame
	await process_frame
	var auth: Node = root.get_node_or_null("AuthService")
	var ps: Node = root.get_node_or_null("ProgressSync")
	var api: Node = root.get_node_or_null("ApiClient")
	if auth == null or ps == null or api == null:
		print("PROBE FAIL: autoloads missing")
		quit(1)
		return
	# Худший случай из жалобы: анонимная гостевая сессия.
	var uid := "probe_guest_progress_1"
	auth.is_authenticated = true
	auth.is_guest = true
	auth.current_user = {"uid": uid, "is_registered": false}
	var plug := FakePlugin.new()
	plug.auth = {"idtoken": "fake_token_for_probe", "localid": uid, "userid": uid}
	auth._plugin_auth = plug
	var fake_fs := FakeFs.new()
	ps._fs_collection_override = fake_fs
	# 1. Гейты обязаны пускать гостя (регресс к фиксу).
	if str(ps._uid()) != uid:
		print("PROBE FAIL: ProgressSync._uid() blocked guest ('%s')" % str(ps._uid()))
		quit(1)
		return
	if not bool(api.has_account()):
		print("PROBE FAIL: ApiClient.has_account() false for guest session")
		quit(1)
		return
	# 2. Реальный push на боевой шлюз до сетевой границы.
	var failures0 := int(ps.cloud_push_failures)
	var sent0 := int(ps.pushes_sent)
	ps.mark_dirty()
	ps.flush_now()
	var waited := 0.0
	while waited < _PUSH_WAIT:
		if int(ps.cloud_push_failures) > failures0 or int(ps.pushes_sent) > sent0:
			break
		await create_timer(0.5).timeout
		waited += 0.5
	if int(ps.cloud_push_failures) <= failures0 and int(ps.pushes_sent) <= sent0:
		print("PROBE FAIL: push never reached network (requests_sent=%d)" % int(api.requests_sent))
		quit(1)
		return
	print("PROGRESS_PUSH OK guest_uid_gate=1 has_account=1 push_attempted=1 failures=%d sent=%d" % [
		int(ps.cloud_push_failures), int(ps.pushes_sent)])
	# Let the request's signal handlers finish before quitting the standalone probe.
	ps._fs_collection_override = null
	auth._plugin_auth = null
	plug.free()
	await create_timer(0.5).timeout
	quit(0)
