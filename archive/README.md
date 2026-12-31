# Archive

Неиспользуемые и устаревшие оверлеи, выведенные из активного набора `src/` во время полного ревью проекта:

- `overlays/activity-feed.html` + `components/activity-feed.css` — статичная лента событий, не используемая в текущей коллекции сцен OBS.
- `overlays/activity-pulse.html` + `components/activity-pulse.css` — старый индикатор активности, не подключённый к активным сценам.

## Восстановление

Чтобы вернуть любой из оверлеев в рабочий набор:

```bash
git mv archive/overlays/<name>.html src/overlays/<name>.html
git mv archive/components/<name>.css src/components/<name>.css
```

После восстановления обновите проверку количества оверлеев в `tests/test_wave3_frontend_ws.py`.
