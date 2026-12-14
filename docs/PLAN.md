# План разработки

Внутренний документ: этапы, статус, отложенные решения. Пользовательская
документация — [README](../README.md), дизайн-концепция — [DESIGN](DESIGN.md),
исследования — [RESEARCH](RESEARCH.md).

## Этапы

- [x] Этап 1 — концепция: токены, палитра, типографика, состояния
- [x] Этап 2 — статический прототип (тест-стенд)
- [x] Этап 3 — базовые сцены + сплит на оверлеи для OBS
- [x] Сцены Starting soon и Focus; мерж starting+intro в одну сцену
- [x] Движок алертов в оверлее (очередь, ASCII-анимации, demo-режим, голосовые донаты TTS и ответы ИИ)
- [x] Каркас моста: WebSocket-сервер + twitch/donationalerts/donatex адаптеры
- [x] Динамические фоны для starting / break / ending (grid drift, ambient pulse, telemetry ticker)
- [x] DonateX-адаптер (SignalR donations + music widget queue)
- [x] ending-card как отдельный оверлей
- [x] Интерактивный чат (Twitch Polls & Predictions в шапке, анонсы /announce, все 540+ бейджей Твича, IBM Plex Sans)
- [x] Графическая веб-панель конфигурации и управления звуками (/settings)
- [x] Разделение на Stream Mode и Config Mode (флаг --settings)
- [x] Windows миграция (`start.bat`, `start.ps1`)
- [x] Темы оформления (`mocha-teal`, `mocha-harmony`, `mocha-mauve`, `mocha-sky`, `classic`) и генератор Twitch-панелей (`/panels`)
- [x] Кросс-платформенный трекер локального плеера (`now-playing.html`, MPRIS / SMTC), синхронизированная караоке-лирика (`LRCLIB` + `.lrc`) и `MediaCoordinator`
- [x] Переходы между сценами: генератор масок OBS Stinger Track Matte (`tools/generate_mattes.py` → `doom-melt.mp4`, `datamosh.mp4`, `scanline.mp4`)
- [x] Бэкап/восстановление конфигурации и System Doctor (`/api/doctor`, `/api/backup/*`)
- [x] Полировка TUI-визуала (`system24` v2): 100% RGB-токенизация тем, ролевые маркеры чата, цветовые роли алертов, динамическая `Ending Card` (`[ending]`), витрина `/preview`
- [x] Оптимизация CPU/RAM для OBS: компактные bounding-box размеры (`?fit=1`), единый `SYSTEM: State`, дифференцированный FPS (`15–60`), `shutdown: true` на эксклюзивных сценах, остановка холостого `rAF`, отказ от CPU-блюра, флаг `sync_scenes.py --compact-layout`
- [ ] Визуальный тест на реальном эфире
- [ ] Чат-бот и расширяемая система наград за баллы канала (следующий этап: Event Bus, `TwitchService` + Helix `send_chat_message`, `RewardRouter`, `bridge/data/`)

## На полях (пост-релизный личный тюнинг OBS — вне обязательных зависимостей репо)

- **`obs-move-transition`** (AUR) — плавные GPU-перелёты камеры и чата между `Main`, `Chatting` и `Focus`.
- **`obs-composite-blur`** (AUR) — аппаратный Dual Kawase blur на GPU (RTX 5070, ~0.1% GPU) как опциональный фильтр под чат/вебку.
- **Пререндеренные бесшовные MP4-фоны (NVDEC, 0% CPU)** для `Starting Soon / BRB / Ending` под основную тему.

## Отмененные / скорректированные решения

- **Автоматизация сцен через obs-websocket**: отклонена для самого моста, так как ручное переключение сцен в OBS Studio привычнее и исключает случайные рассинхроны.
- **Виджет Now Playing**: изначально был отложен, позже возвращён в компактном варианте с авто-скрытием и телесуфлёром текстов песен для сцен Starting Soon / BRB / Main.

## Принятые ключевые решения (хронология)

1. TUI-эстетика как общий язык; палитра BASE/SURFACE/ACCENT/TEXT/MUTED/DANGER.
2. Шрифты Space Grotesk (display), IBM Plex Mono (interface/TUI widgets) и IBM Plex Sans (chat messages с нативной кириллицей).
3. WARNING `#E9B13C` (глубокое золото), DANGER `#E5484D` (глубокий красный).
4. Сплит на прозрачные оверлеи вместо монолитных страниц: слои собираются в OBS, холст фикс. 1920×1080.
5. Алерты — простое окошко с тонкой обводкой; печать заголовка со spinner + ASCII-прогресс-бар, динамически растягивающийся под длину голосового доната.
6. Мост: локальный демон без публичного URL; события нормализуются в единые JSON структуры; оверлей переподключается сам.
