extends Node
# Smoke на исправленный паттерн root.<autoload>: раньше падал с
# "Invalid access to property or key ... on a base object of type 'Window'".
func _ready() -> void:
	var ok := true
	var url := FriendChatDialog.get_api_base_url()
	var url_ok := url.begins_with("http")
	print("ROOTFIX_api_url_ok=", url_ok, " url=", url)
	ok = ok and url_ok
	var hdrs := FriendChatDialog._get_auth_headers()
	print("ROOTFIX_headers_ok=true len=", hdrs.size())
	# прямая проверка: get_node_or_null от root для каждого автолоада из бага
	var r := get_tree().root
	for n in ["NetworkManager", "AuthService", "Firebase"]:
		var node = r.get_node_or_null(n)
		print("ROOTFIX_autoload_", n, "=", node != null)
		ok = ok and node != null
	print("ROOTFIX_ALL_", "PASS" if ok else "FAIL")
	get_tree().quit(0 if ok else 1)
