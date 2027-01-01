# Оглавление руководства

Основной маршрут пронумерован. Остальные инструкции нужны по ситуации.

## Настройка рабочего компьютера

Подготовьте Mac и проверьте, что агент отвечает из терминала.

1. [Проверьте характеристики Mac][platform]
2. [Определите, какие данные и действия доверить агенту][security]
3. [Подготовьте команды терминала][cli-tools]
4. [Получите первый ответ в OpenCode CLI][opencode]

### Где запустить модель

**В облаке:** [сравните способы доступа и оплаты][llm-subscriptions].

**На Mac:** достаточно одной модели.

- [Как выбрать локальную модель][model-catalog]
- [Как установить LM Studio и запустить модель][local-inference]
- [Как подключить модель к OpenCode][first-local-answer]

### Если нужен прокси

[Настройте OpenCode][opencode-proxy]. Если прокси ещё нет,
начните с [установки Throne][proxy-install].

### Дополнительные приложения

- [OpenCode Desktop: установка приложения][desktop]
- [iTerm2: команда от ИИ и проверка перед запуском][iterm2]
- Zed: [первый ответ встроенного агента][zed] или
  [внешний агент OpenCode через ACP][acp].
- [Hex: локальная диктовка на русском][hex]

## Базовые инструменты в рабочем репозитории

[Получите учебные файлы](README.md#получите-учебные-файлы).
В отдельной папке вы проверите правку агента и автоматизируете тесты.

1. [Создайте учебный проект и задайте правила в `AGENTS.md`][project-instructions]
2. [Поручите агенту изменить `greet.sh` и проверьте правку][first-change]
3. [Сохраните проверки в Taskfile][taskfile]
4. [Проверьте готовность изменения к коммиту][quality]
    - [Линтеры Markdown, YAML, shell и Dockerfile][linters]
    - [`prek`/`pre-commit` и Gitleaks][hooks]

### Дополнительные инструменты проекта

- [Проверка сборки в Docker][docker] — если проект поставляется в образе.
- [Чтение одной задачи GitHub][github-cli]
- [Чтение одного обновления Telegram-бота][telegram-cli]
- [Локальный инструмент MCP и проектный скилл][mcp-skills]

### Мобильное рабочее место

На Android запустите локальный MCP в Termux и подключите RikkaHub
к выбранным чатам Telegram.

- [Установите TG_AITool в Termux][mobile-termux]
- [Подключите Telegram к RikkaHub через локальный MCP][mobile-rikkahub]

## Для авторов

[README репозитория](../../README.md) — как применять Taskfile, OpenSpec и ревью
к самой книге.

[platform]: foundation/platform/README.md
[security]: foundation/security/README.md
[cli-tools]: foundation/cli-tools/README.md
[model-catalog]: models/catalog/README.md
[first-local-answer]: models/first-local-answer/README.md
[local-inference]: models/local-inference/README.md
[proxy-install]: routing/throne/README.md
[opencode]: workbench/opencode/README.md
[desktop]: workbench/opencode/README.md#установка-opencode-desktop
[project-instructions]: workbench/project-instructions/README.md
[first-change]: workbench/first-change/README.md
[iterm2]: workbench/iterm2/README.md
[zed]: workbench/zed/README.md
[hex]: workbench/hex/README.md
[github-cli]: integrations/github-cli/README.md
[telegram-cli]: integrations/telegram-cli/README.md
[taskfile]: quality/taskfile/README.md
[quality]: quality/README.md
[hooks]: quality/hooks/README.md
[linters]: quality/linters/README.md
[docker]: quality/docker/README.md
[llm-subscriptions]: practical/llm-subscriptions/README.md
[mcp-skills]: practical/mcp-skills/README.md
[mobile-termux]: mobile/termux/README.md
[mobile-rikkahub]: mobile/telegram-rikkahub/README.md
[acp]: practical/acp/README.md
[opencode-proxy]: routing/opencode-proxy/README.md
