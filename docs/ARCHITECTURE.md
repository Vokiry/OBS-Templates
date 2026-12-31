# SYSTEM — Архитектура и руководство разработчика

Этот документ содержит внутреннее техническое описание архитектуры проекта, протоколов моста и инструкции по разработке. Краткое руководство пользователя находится в [README.md](../README.md).

---

## 1. Архитектура системы

```
obs-templates/
├── src/
│   ├── tokens/          # Дизайн-токены Vokiry Design System v1.0 (Swiss Obsidian / Glacial Harmony + пресеты)
│   ├── base/            # Базовые стили: fonts / reset / overlay / swiss-obsidian
│   ├── assets/brand/    # Фирменный знак L8 //V Orbital (vokiry-mark.svg, favicon.svg, mono-light)
│   ├── components/      # Визуальные модули (chat, alerts, countdown, background, now-playing, media-request, tts)
│   ├── overlays/        # Прозрачные browser sources (1920×1080, data-density="broadcast") для OBS Studio
│   ├── dock/            # Встроенная OBS док-панель управления (Stream Mode, data-density="cockpit")
│   ├── settings/        # Веб-панель конфигурации и аудиофайлов (Config Mode, Swiss Obsidian 1px matrix)
│   ├── panels/          # Генератор графических Twitch-панелей (Config Mode, Canvas 2D)
│   ├── transitions/     # Видео-маски переходов OBS Stinger (doom-melt, datamosh, scanline) и превью
│   ├── sounds/          # Локальные аудиофайлы и sounds.json
│   └── fonts/           # Локальные woff2 шрифты (Unbounded, Geologica, JetBrains Mono — нативная кириллица)
├── bridge/              # Локальный асинхронный мост событий (Python, aiohttp, websockets)
│   ├── alerts_bridge.py # Точка входа и CLI-раннер сервера
│   ├── config.toml      # Локальная конфигурация пользователя
│   ├── core/            # Broadcaster, AdapterManager, MediaCoordinator, security
│   ├── server/          # Фабрика приложения aiohttp и модульные роуты (routes/)
│   ├── services/        # Сервисы: tts/ (модульный TTS), media_service, lyrics_service, goal, sound, toml, backup, doctor
│   ├── tts_plugins/     # Опциональные drop-in плагины пользовательских TTS-движков (register(registry))
│   ├── models/tts/      # Скачанные локальные ONNX-модели голосов (игнорируется git)
│   └── adapters/        # Адаптеры внешних сервисов (Twitch, Twitch Chat, DA, DonateX)
├── obs/                 # Генератор, синхронизатор и коллекция сцен для OBS Studio
├── tools/               # Утилиты разработки (generate_mattes.py)
├── tests/               # Модульные, интеграционные и регрессионные тесты (pytest + JS)
└── docs/                # Внутренняя документация проекта
```

---

## 2. Единый сервер (`alerts_bridge.py`)

Демон моста объединяет раздачу статических файлов и вещание событий в реальном времени на едином порту (`8787` по умолчанию) и работает в двух режимах:

### Режимы работы:
- **Stream Mode (по умолчанию)**: чистый сервер прямого эфира. В памяти работают только оверлеи, WebSocket-шина и док-панель. Нагрузка на память и CPU сведена к абсолютному минимуму.
- **Config Mode (`--settings`)**: режим настройки стрима до эфира. Дополнительно монтирует веб-панель `/settings` и API безопасного изменения конфигурационных файлов.

### Маршруты HTTP:
- **`/`** — автоматический редирект на пульт управления (`/dock`).
- **`/dock`** — веб-интерфейс панели управления для Custom Browser Docks в OBS.
- **`/settings`** — графическая веб-панель настроек (доступна **только** при запуске с флагом `--settings`; в Stream Mode возвращает `404`).
- **`/preview`** — витрина предпросмотра всех компактных (`?fit=1`) оверлеев и переключения тем (доступна **только** с `--settings`).
- **`/panels`** — генератор Twitch-панелей в стилистике Swiss Obsidian (доступен **только** с флагом `--settings`; статика `/src/settings/*`, `/src/panels/*`, `/src/preview/*` также жёстко закрыта в Stream Mode).
- **`/src/...`** — раздача оверлеев, стилей, компонентов, локальных шрифтов, переходов и звуков.
- **`/events`** — WebSocket-шина (`ws://127.0.0.1:8787/events`). Поддерживает фильтрацию по топикам (`?topics=theme_update,goal_update,...`; без параметра клиент получает все события) и кэширование состояний (статус сцены, тема, DND, активный опрос, прогноз, смайлы, бейджи, цель, текущий трек, лирика) для мгновенной доставки новым оверлеям.
- **`GET /health`** — JSON-статус работы сервера, количества подключённых оверлеев, активных адаптеров, темы, DND и режима настроек.
- **`GET /api/doctor` / `GET /api/system/doctor`** — расширенная диагностика всех модулей (защищено same-origin / API key).
- **`GET /api/config` / `POST /api/config`** — чтение и атомарное сохранение настроек в `config.toml` (с валидацией, сохранением `.bak` бэкапа и live-перезагрузкой адаптеров) и `sounds.json`.
- **`GET /api/backup/export` / `POST /api/backup/import`** — экспорт и транзакционное восстановление архива конфигурации, звуков и сцен.
- **`POST /api/sounds/upload`** — загрузка пользовательских аудиофайлов (`.wav`, `.mp3`, `.ogg`, `.flac`) в `src/sounds/`.
- **`GET /api/twitch/badges`** — полный каталог 540+ официальных графических бейджей Twitch (включая все Drops).
- **`GET /api/media/status` / `GET /api/media/cover` / `POST /api/media/control` / `POST /api/media/skip`** — статус и управление локальным плеером (MPRIS / SMTC) и очередью заказов DonateX.
- **`POST /api/donations/skip`** — моментальный скип доната в DonateX, DonationAlerts и гашение алерта на экране.
- **`POST /api/tts/stop`** — немедленная остановка очереди и воспроизведения чат-TTS.
- **`POST /api/tts/test`** *(Config Mode)* — синхронная проверка синтеза речи выбранного провайдера/голоса с немедленным ответом `{ok, provider, voice}`.
- **`POST /api/transitions/regenerate`** *(Config Mode)* — перегенерация grayscale-масок `src/transitions/*.mp4` через `ffmpeg`.
- **`GET /api/tts/providers`** *(Config Mode)* — список зарегистрированных провайдеров TTS (включая плагины из `bridge/tts_plugins/`), статус рантайма `sherpa-onnx` и каталог моделей.
- **`POST /api/tts/models/install` / `DELETE /api/tts/models/{voice_id}`** *(Config Mode)* — безопасная установка (с защитой от TarSlip) и удаление локальных ONNX-моделей в `bridge/models/tts/`.
- **`POST /api/tts/runtime/install`** *(Config Mode)* — опциональная установка `bridge/requirements-local-tts.txt` (`sherpa-onnx`, бинарными колёсами).
- **`POST /notify`** — HTTP API для эмуляции или внешней отправки событий:
  ```bash
  # Пример отправки алерта:
  curl -X POST http://127.0.0.1:8787/notify \
    -H 'Content-Type: application/json' \
  -H 'Referer: http://127.0.0.1:8787/dock' \
    -d '{"kind": "donate", "user": "Alex", "amount": "$25.00", "message": "Good stream!"}'

  # Пример отправки сообщения в чат:
  curl -X POST http://127.0.0.1:8787/notify \
    -H 'Content-Type: application/json' \
  -H 'Referer: http://127.0.0.1:8787/dock' \
    -d '{"type": "chat", "user": "Tester", "text": "RainTime hello chat"}'

  # Пример смены состояния сцены:
  curl -X POST http://127.0.0.1:8787/notify \
    -H 'Content-Type: application/json' \
  -H 'Referer: http://127.0.0.1:8787/dock' \
    -d '{"type": "status", "state": "brb"}'
  ```

### Авторизация API и WebSocket

- На loopback (`127.0.0.1`, `localhost`, `::1`) браузерные клиенты используют строгую same-origin проверку scheme/host/port. Клиенты WebSocket без Origin получают только события и не могут отправлять команды управления.
- При не-loopback bind для изменяющих API, чтения конфигурации/backup и команд WebSocket обязателен session API key из журнала запуска. Для браузерного UI его можно передать один раз как `?key=...`; ключ сохраняется только в `sessionStorage` текущей вкладки. Для API-клиентов используется `Authorization: Bearer <key>`.
- Заголовки `Origin`, `Referer` и `Host` проверяются независимо, что предотвращает CSRF и DNS-rebinding bypass.
- Требуется **Python 3.11+**. MCP-сервер `tools/obs_mcp_server.py` ограничивает сохранение скриншотов директорией `OBS_MCP_SAVE_DIR` (по умолчанию `<tempdir>/obs-mcp-screenshots`) и разрешает только read-only `obs_call_request`, если не задан `OBS_MCP_ALLOW_RAW_REQUESTS=1`. Неиспользуемые старые оверлеи перенесены в `archive/`.

---

## 3. Модели событий WebSocket

Все сообщения передаются в формате JSON:

### Алерт (`type: "alert"`):
```json
{
  "type": "alert",
  "kind": "donate | sub | resub | gift | raid | cheer | follow",
  "title": "DONATION",
  "body": "username · $25.00",
  "user": "username",
  "amount": "$25.00",
  "message": "Привет стримеру!",
  "voiceUrl": "https://cdn.donatex.gg/donation-voices/123.mp3",
  "aiVoiceUrl": "https://cdn.donatex.gg/ai/456.mp3",
  "aiResponse": "Капитан на связи! Спасибо за донат."
}
```

### Чат (`type: "chat"`):
```json
{
  "type": "chat",
  "subtype": "message | announcement | reward",
  "user": "ViewerNick",
  "text": "Hello world RainTime",
  "color": "#63E6BE",
  "announcementColor": "PRIMARY | BLUE | GREEN | ORANGE | PURPLE",
  "rewardTitle": "Попить воды",
  "rewardCost": 350,
  "badges": [
    { "set": "broadcaster", "version": "1" },
    { "set": "elden-ring-recluse", "version": "1" }
  ],
  "emotes": [
    {
      "id": "25",
      "start": 0,
      "end": 5,
      "url": "https://static-cdn.jtvnw.net/emoticons/v2/25/default/dark/2.0"
    }
  ]
}
```

### Голосование / Опрос (`type: "poll"`):
```json
{
  "type": "poll",
  "action": "begin | progress | end",
  "id": "poll-uuid",
  "title": "Играем сегодня в хоррор?",
  "status": "active | completed | terminated",
  "totalVotes": 42,
  "endsAt": "2026-10-24T18:30:00Z",
  "choices": [
    { "id": "1", "title": "Да, обязательно!", "votes": 30, "percent": 71.4 },
    { "id": "2", "title": "Нет, давай чилл", "votes": 12, "percent": 28.6 }
  ]
}
```

### Прогноз / Ставки (`type: "prediction"`):
```json
{
  "type": "prediction",
  "action": "begin | progress | lock | end",
  "id": "pred-uuid",
  "title": "Выиграем следующую катку?",
  "status": "ACTIVE | LOCKED | RESOLVED",
  "totalPoints": 75300,
  "winningOutcomeId": "1",
  "outcomes": [
    { "id": "1", "title": "Победа", "color": "blue", "points": 51200, "percent": 68, "users": 70, "isWinner": true },
    { "id": "2", "title": "Поражение", "color": "pink", "points": 24100, "percent": 32, "users": 35 }
  ]
}
```

### Состояние сцены (`type: "status"`):
```json
{
  "type": "status",
  "state": "starting | main | chatting | focus | brb | ending"
}
```

### Управление таймером (`type: "countdown_control"`):
```json
{
  "type": "countdown_control",
  "action": "set | adjust | pause | resume | toggle_pause | reset",
  "minutes": 10,
  "deltaSeconds": 60
}
```

---

## 4. Автозапуск через Systemd (Linux)

Для постоянной фоновой работы без открытия терминала:

Создай файл `~/.config/systemd/user/system-bridge.service`:
```ini
[Unit]
Description=SYSTEM alerts & overlay bridge
After=network.target

[Service]
WorkingDirectory=%h/OBS-Templates/bridge
ExecStart=%h/OBS-Templates/bridge/.venv/bin/python alerts_bridge.py
Restart=on-failure
RestartSec=3

[Install]
WantedBy=default.target
```

Команды управления:
```bash
systemctl --user daemon-reload
systemctl --user enable --now system-bridge.service
systemctl --user status system-bridge.service
```

---

## 5. Руководство для разработчиков компонентов

- **Стилизация**: CSS-файл размещается рядом с компонентом в `src/components/`, имена классов имеют префикс компонента (`.chat__*`, `.alert__*`), геометрия строится строго по токенам из `src/tokens/tokens.css` (радиус 0px, 1px границы).
- **Изоляция скриптов**: все JS-скрипты оверлеев и компонентов оборачиваются в IIFE (`(() => { ... })()`), чтобы предотвратить конфликт глобальных переменных при подключении в общие страницы.
- **Адаптеры**: новый адаптер создаётся в `bridge/adapters/<name>.py` с асинхронной функцией `run(config, broadcast)` и функцией `get_status()`, после чего регистрируется в `AdapterManager._prepare_sections()` в `bridge/core/adapter_manager.py`.

---

## 6. Известные ограничения OBS Studio / CEF и обязательные воркараунды

Ниже зафиксированы неинтуитивные ограничения внешней среды (OBS Studio, `obs-browser`, CEF OSR на Linux), из-за которых в проекте намеренно используются конкретные воркараунды. **Не «упрощайте» и не удаляйте их без живой визуальной проверки переключения всех сцен в OBS.**

### 6.1. Обязательный `restart_when_active: true` для всех Browser Sources в OBS (Linux software CEF OSR)

- **Проблема**: На Linux (в частности NVIDIA / Wayland+XCB, OBS 33+, `obs-browser` 2.27+, CEF 156/158) `obs-browser` отключает аппаратное ускорение браузерных источников (`Blacklisted driver detected, disabling browser source hardware acceleration`) и работает в режиме программного Off-Screen Rendering (OSR).
  Если у browser-источника выставлены одновременно `shutdown: false` и `restart_when_active: false`:
  1. При уходе источника в неактивное состояние (`active` refcount падает `1 → 0` — источник отсутствует на новой сцене, либо присутствует на ней с `visible: false`, как `SYSTEM: State` на `SYSTEM: Main`) `obs-browser` вызывает `WasHidden(true)` и уничтожает GL-текстуру.
  2. При возврате в активную сцену (`0 → 1`) программный CEF OSR регулярно **не пересоздаёт/не перерисовывает текстуру** — источник остаётся полностью прозрачным (`RGBA 0,0,0,0`) навсегда.
  3. Никакие JS-трюки на стороне страницы (`touchCompositor()`, `requestAnimationFrame`, смена CSS/темы, WebSocket-события, даже 250ms DOM-тики в `now-playing.html`) не оживляют «залипшую» текстуру — помогает только `Reload`/`Refresh` источника.
- **Почему нельзя «сделать проще» (`restart_when_active: false`)**: Интуитивно кажется, что `restart_when_active: false` нужен для persistent-источников (`Alerts`, `TTS`, `Media Request`, `Now Playing`, `Goal`), чтобы смена сцены не обрывала звук или видео. На практике в `obs-browser` флаг `restart_when_active: true` перезагружает источник **только при переходе `active` из `0 → 1`**. Пока источник присутствует в обеих сценах (`Main ↔ Starting Soon ↔ Chatting ↔ Break`), его счётчик активности остаётся `≥ 1` и **перезагрузка не происходит** (звук, алерты и YouTube не обрываются).
- **Обязательное правило**:
  - В `obs/generate_collection.py` **все** `browser_source` должны иметь `restart_when_active: True` (покрыто регрессионным тестом `test_obs_collection_sources_restart_when_active_and_no_orphans` в `tests/test_network_and_media.py`).
  - Нестатусным и лёгким оверлеям без аудио/очереди (включая `SYSTEM: State`, `Background`, `Countdown`, `Ending Card`, `Chat (Starting Soon)`, `Chat`) дополнительно ставится `shutdown: True`, чтобы они не занимали память и CPU на сценах, где скрыты; их актуальное состояние мгновенно восстанавливается при подключении к `/events` из кэша `Broadcaster`.
  - Аудио/видео-источники (`SYSTEM: Alerts`, `SYSTEM: TTS`, `SYSTEM: Media Request`) и рабочие виджеты `Main` (`SYSTEM: Chat (Main Sidebar)`, `SYSTEM: Now Playing`, `SYSTEM: Goal`) сохраняют `shutdown: False` + `restart_when_active: True`.

### 6.2. Запуск OBS на Linux Wayland (`QT_QPA_PLATFORM=xcb`)

- **Проблема**: Под чистым Wayland (KDE/GNOME) часть плагинов OBS (включая `obs-browser` CEF и сторонние доки) страдает от артефактов/крашей рендера окон.
- **Воркараунд**: `start.sh --obs` намеренно выставляет `QT_QPA_PLATFORM=xcb` при запуске `obs`.

### 6.3. Отсутствие `backdrop-filter: blur(...)` в CSS оверлеев

- **Проблема**: Из-за программного CEF OSR на Linux каждый `backdrop-filter: blur()` пересчитывается на CPU каждый кадр, резко поднимая нагрузку OBS.
- **Воркараунд**: Вместо размытия используются плотные полупрозрачные поверхности `--color-overlay` / `--color-surface` (покрыто тестом в `tests/test_wave3_frontend_ws.py`).

### 6.4. Задержка активации YouTube stream relay (`available_at` / `sefc=1`)

- **Проблема**: GoogleVideo/YouTube для извлечённых через `yt-dlp` прямых потоков выставляет серверное окно активации (~5 с, параметры `available_at` / `sefc=1`), из-за чего мгновенный GET возвращает `HTTP 403`.
- **Воркараунд**: В `bridge/services/network_service.py` и `bridge/server/routes/media_routes.py` используется `yt-dlp[default]` (с `yt-dlp-ejs`) и обязательное ожидание активации URL перед проксированием в `<video>` оверлея `media-request.html`.
