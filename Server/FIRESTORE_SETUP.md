# Firebase Auth / Firestore и синхронизация игрового прогресса

Firebase остаётся провайдером входа и источником legacy-профиля/социальных
данных. **Сохранение игрового progression больше не использует Firestore**:
зарегистрированный клиент вызывает HTTP API игрового сервера и передаёт Firebase
ID token в `Authorization: Bearer …`.

## HTTP API прогресса

- `POST /api/progress/load` возвращает `data.payload`, `data.revision` и
  `data.updated_at`.
- `POST /api/progress/save` принимает `{ "payload": "<JSON string>",
  "revision": N, "device_id": "…" }`.
- Запись использует optimistic concurrency: сервер сохраняет её только при
  совпадении `revision`; устаревшая ревизия возвращает HTTP 409
  (`revision_conflict`). Клиент читает актуальный снимок, сливает progression и
  повторяет запись уже с новой ревизией.
- Снимки лежат в таблице `player_progress` в PostgreSQL. SQLite разрешён только
  явно для тестов (`CHAT_ALLOW_SQLITE=1`, `CHAT_SQLITE_PATH=…`).
- HTTP gateway ограничивает размер тела, а `Server/progress_validation.py`
  проверяет whitelist, структуру и диапазоны перед записью.

В аккаунт передаются только `Turrets`, `Spells`, `LevelOption`, выбранные поля
`Promotion`, `Mastery` и `PathOfGlory.level/progress`. Деньги и другие ресурсы,
чеки наград, задания, косметика/скины, магазин, `PathOfGlory.vip` и
`rewards_level_get`, а также настройки устройства остаются локальными и никогда
не входят в снимок progress API. Это не является серверно-авторитетной
экономикой: API проверяет форму/диапазоны, но не начисляет игровые награды.
Гостевой прогресс продолжает храниться локально в `user://accounts/guest/`.

## Firebase

В Firebase → Authentication включите используемые приложением способы входа
(например, Email/Password и Google). Firestore остаётся для ещё используемых
профильных/социальных данных; подколлекция `users/{uid}/progress/save` больше
не нужна. Правило для неё удалено из `Server/firestore.rules` и может быть
убрано из опубликованных rules при следующем деплое.

## Поток входа

1. `AuthService` восстанавливает зарегистрированный аккаунт и загружает его
   локальный слот.
2. `ProgressSync` читает `/api/progress/load`; при пустом серверном состоянии
   отправляет локальный progression с `revision: 0`.
3. Если обе стороны содержат разные progression-данные, UI предлагает выбрать
   локальный снимок или снимок игрового сервера. При выборе сервера локальные
   кошелёк, чеки наград и VIP остаются нетронутыми.
4. При тихом восстановлении сессии клиент объединяет progression без диалога,
   затем отправляет объединённый снимок, если он отличается от сервера.
