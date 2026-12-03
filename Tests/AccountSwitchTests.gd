# Tests/AccountSwitchTests.gd
## Проверка разделения локальных сохранений по аккаунтам (Tests/run_account_tests.sh).
extends Node

const AccountStorage = preload("res://Systems/AccountStorage.gd")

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
	print("=== Account isolation tests ===")
	_test_slug_sanitizing()
	_test_separate_slots()
	_test_legacy_migration()
	_test_skin_service_uses_account_slot()
	_test_data_manager_switch()

	print("=== checks: %d, failures: %d ===" % [_checks, _failures])
	if _failures == 0:
		print("ACCOUNT_TESTS PASS")
	else:
		printerr("ACCOUNT_TESTS FAIL")
	get_tree().quit(0 if _failures == 0 else 1)

func _test_slug_sanitizing() -> void:
	print("[slug]")
	_check(AccountStorage.sanitize("guest_172345") == AccountStorage.GUEST_SLUG, "любой гостевой uid попадает в один гостевой слот")
	_check(AccountStorage.sanitize("") == AccountStorage.GUEST_SLUG, "пустой uid — гостевой слот")
	_check(AccountStorage.sanitize("abcDEF123") == "abcDEF123", "обычный uid сохраняется как есть")
	var dirty: String = AccountStorage.sanitize("../../etc/passwd")
	_check(not dirty.contains("/") and not dirty.contains(".."), "uid не может выйти из папки аккаунта")
	_check(AccountStorage.sanitize("guest_x") == AccountStorage.sanitize("guest_y"), "гостевые сессии делят один локальный слот")

func _test_separate_slots() -> void:
	print("[slots]")
	var file_name: String = "account_test_payload.json"
	AccountStorage.write_json(file_name, {"owner": "A", "money": 100}, "test_uid_a")
	AccountStorage.write_json(file_name, {"owner": "B", "money": 999}, "test_uid_b")
	var a: Variant = AccountStorage.read_json(file_name, "test_uid_a")
	var b: Variant = AccountStorage.read_json(file_name, "test_uid_b")
	_check(typeof(a) == TYPE_DICTIONARY and str((a as Dictionary).get("owner", "")) == "A", "слот аккаунта A читает свои данные")
	_check(typeof(b) == TYPE_DICTIONARY and str((b as Dictionary).get("owner", "")) == "B", "слот аккаунта B читает свои данные")
	_check(AccountStorage.path_for(file_name, "test_uid_a") != AccountStorage.path_for(file_name, "test_uid_b"), "пути слотов различаются")
	_check(not AccountStorage.exists(file_name, "test_uid_empty"), "у нового аккаунта нет чужих файлов")

func _test_legacy_migration() -> void:
	print("[migration]")
	var marker_path: String = AccountStorage.LEGACY_MIGRATION_MARKER
	var marker_backup: String = ""
	if FileAccess.file_exists(marker_path):
		var backup_file: FileAccess = FileAccess.open(marker_path, FileAccess.READ)
		if backup_file != null:
			marker_backup = backup_file.get_as_text()
			backup_file.close()
		DirAccess.remove_absolute(marker_path)
	var legacy_name: String = "legacy_migration_probe.json"
	var legacy_path: String = "user://" + legacy_name
	var file: FileAccess = FileAccess.open(legacy_path, FileAccess.WRITE)
	file.store_string(JSON.stringify({"money": 4321}))
	file.close()
	_check(AccountStorage.migrate_legacy(legacy_name, "migr_uid"), "старый общий файл переезжает в слот аккаунта")
	var migrated: Variant = AccountStorage.read_json(legacy_name, "migr_uid")
	_check(typeof(migrated) == TYPE_DICTIONARY and int((migrated as Dictionary).get("money", 0)) == 4321, "данные миграции не потерялись")
	_check(not AccountStorage.migrate_legacy(legacy_name, "migr_uid_2"), "миграция выполняется один раз, а не для каждого аккаунта")
	DirAccess.remove_absolute(legacy_path)
	if not marker_backup.is_empty():
		var restore_file: FileAccess = FileAccess.open(marker_path, FileAccess.WRITE)
		if restore_file != null:
			restore_file.store_string(marker_backup)
			restore_file.close()

func _test_skin_service_uses_account_slot() -> void:
	print("[skins]")
	var skin_service = load("res://Systems/SkinService.gd")
	var save_path: String = skin_service._get_save_path()
	var temp_path: String = skin_service._get_temp_path()
	var slot_dir: String = AccountStorage.account_dir()
	_check(save_path.begins_with(slot_dir), "магазин скинов пишет в слот аккаунта, а не в общий файл")
	_check(temp_path.begins_with(slot_dir), "временный файл скинов тоже внутри слота аккаунта")
	_check(save_path != AccountStorage.path_for("resurse.json", "other_uid"), "путь скинов зависит от uid")

func _test_data_manager_switch() -> void:
	print("[datamanager]")
	var auth: Node = get_node_or_null("/root/AuthService")
	_check(auth != null, "AuthService доступен")
	if auth == null:
		return
	var original_user: Dictionary = auth.current_user.duplicate(true)
	var original_auth: bool = auth.is_authenticated
	var original_guest: bool = auth.is_guest

	auth.current_user = {"uid": "switch_uid_a", "nickname": "A", "is_registered": true}
	auth.is_authenticated = true
	auth.is_guest = false
	DataManager.load_game_data()
	DataManager.data_money = 777
	DataManager.write_file()
	_check(int(DataManager.data_money) == 777, "аккаунт A сохранил своё золото")
	_check(FileAccess.file_exists(AccountStorage.path_for("resurse.json", "switch_uid_a")), "сохранение A лежит в слоте A")

	auth.current_user = {"uid": "switch_uid_b", "nickname": "B", "is_registered": true}
	DataManager.reload_for_current_account()
	_check(int(DataManager.data_money) != 777, "после входа в аккаунт B чужие деньги не подтянулись")
	_check(DataManager.created_fresh_for_account, "для нового аккаунта создан чистый слот")
	DataManager.apply_cloud_wallet(1234)
	_check(int(DataManager.data_money) == 1234, "чистый слот подхватывает золото из облачного профиля")

	auth.current_user = {"uid": "switch_uid_a", "nickname": "A", "is_registered": true}
	DataManager.reload_for_current_account()
	_check(int(DataManager.data_money) == 777, "при возврате в аккаунт A его прогресс на месте")

	auth.current_user = original_user
	auth.is_authenticated = original_auth
	auth.is_guest = original_guest
	for slug in ["switch_uid_a", "switch_uid_b", "test_uid_a", "test_uid_b", "migr_uid", "migr_uid_2", "test_uid_empty"]:
		_remove_dir_recursive(AccountStorage.account_dir(slug))
	DataManager.load_game_data()

func _remove_dir_recursive(path: String) -> void:
	if not DirAccess.dir_exists_absolute(path):
		return
	var dir: DirAccess = DirAccess.open(path)
	if dir == null:
		return
	for file_name in dir.get_files():
		DirAccess.remove_absolute(path + "/" + file_name)
	for sub_dir in dir.get_directories():
		_remove_dir_recursive(path + "/" + sub_dir)
	DirAccess.remove_absolute(path)
