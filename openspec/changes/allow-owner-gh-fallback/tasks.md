# Задачи

- [x] Обновить `AGENTS.md`, `docs/agents/autodev.md`, `docs/AUTOMATION.md`,
  `docs/tools/github.md` и `docs/WORKSPACE.md`: Apps как основной путь,
  личный `gh` только как резерв по прямому поручению.
- [x] Уточнить сценарий отказа App в `separate-autodev-instructions`:
  отказ App не даёт полномочий, но резерв возможен при отсутствии варианта бота.
- [x] Передавать границы резерва в `autodev_prompt()` и покрыть тестом.
- [x] Проверить отсутствие противоречий и битых ссылок.
- [x] Выполнить `task lint` и `python3 -B -m unittest discover -s hack/tests`.

Проверены 394 теста Python и `task lint`: 33 изменения OpenSpec, 240 файлов
Markdown без ошибок. Ссылки на `AGENTS.md#ручная-работа-с-github` ведут
на существующий раздел.
