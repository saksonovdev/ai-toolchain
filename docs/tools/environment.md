# Требования для работы над руководством

Для проверок OpenSpec и Markdown нужны:

- [Task](https://taskfile.dev/) 3.39.0 или новее
- Node.js 22 LTS (не ниже 22.20) с поставляемыми npm и `npx`
- Доступ к реестру npm при первом запуске без кэша

Запускайте задачи из корня репозитория. Они не требуют AI Harness или
настроек родительского каталога.

## Версии инструментов

Сверено 3 декабря 2026 года. Минимум означает требование проекта,
закреплённая версия — то, что запускает Taskfile, а версия прогона —
то, на чём проверили конкретный сценарий. Более свежий релиз сам по себе
не подтверждает, что сценарий на нём работает.

| Инструмент | В репозитории | Актуальный выпуск | Вывод |
| --- | --- | --- | --- |
| Task | Проверяемый минимум `3.39.0` | [`3.55.0`](https://github.com/go-task/task/releases/tag/v3.55.0) | Используйте `3.39.0` или новее |
| Node.js | Минимум `22.20.0` для OpenSpec и skills CLI | [LTS: `22.23.5`, `24.23.0`, `26.14.0`](https://nodejs.org/dist/index.json) | Для ветки 22 берите свежий патч; текущий `task lint` прошёл и на минимуме `22.20.0` |
| npm / `npx` | Отдельная версия не закреплена | [`12.2.3`](https://www.npmjs.com/package/npm/v/12.2.3) | npm 12.2.3 не поддерживает Node.js 22.20.0; используйте npm из поставки Node.js |
| OpenSpec | Закреплён `2.3.0` в [`.tasks/openspec.yml`](../../.tasks/openspec.yml) | [`2.3.0`](https://github.com/Fission-AI/OpenSpec/releases/tag/%40fission-ai%2Fopenspec%402.3.0) | `spec:list-changes` и `lint` прошли на Node.js 22.20.0 |
| markdownlint-cli2 | Закреплён `0.18.1` в [`hack/scripts/markdownlintw.sh`](../../hack/scripts/markdownlintw.sh) | [`0.24.2`](https://github.com/DavidAnson/markdownlint-cli2/releases/tag/v0.24.2) | Один пин для Task и хука |
| skills CLI | Закреплён `1.10.0` в [`.tasks/skills.yml`](../../.tasks/skills.yml) | [`1.10.0`](https://www.npmjs.com/package/skills/v/1.10.0) | Пин актуален |
| Gitleaks | Проверен `8.30.1`; установка в [`.tasks/gitleaks.yml`](../../.tasks/gitleaks.yml) | [Формула Homebrew](https://formulae.brew.sh/formula/gitleaks) | Без пина: задачи используют бинарник из `PATH` |
| Скиллы проекта | Четыре ревизии и хеши в [`skills-lock.json`](../../skills-lock.json) | Git-коммиты вместо номеров выпусков | Хеши совпадают с закреплёнными источниками; обновлять только намеренно |
| Git | Нужен для восстановления скиллов, без пина | [`2.56.1`](https://git-scm.com/install/) | Отдельный минимум не задан |
| ripgrep (`rg`) | Проверен `16.0.0`, без пина | [`16.0.0`](https://formulae.brew.sh/formula/ripgrep) | Поиск по содержимому |
| `fd` | Проверен `10.5.2`, без пина | [`10.5.2`](https://formulae.brew.sh/formula/fd) | Поиск файлов по имени |
| `jq` | Проверен `1.8.2`, без пина | [`1.8.2`](https://formulae.brew.sh/formula/jq) | Чтение JSON |
| `yq` (Mike Farah) | Необязателен, `4.54.3` на референсном Mac | [`4.54.3`](https://formulae.brew.sh/formula/yq) | Чтение YAML |
| Homebrew | Используется для установки OpenCode CLI и Throne, без пина | [`7.0.19`](https://github.com/Homebrew/brew/releases/tag/7.0.19) | Версии пакетов задают официальные tap, а не текущая версия Homebrew |
| `curl` | Используется для запросов в статьях, без пина | [`8.23.0`](https://curl.se/) | Upstream-релиз не равен системной версии `curl` в macOS и не является минимумом |
| macOS | `26.7.3` на [референсном Mac](../../src/content/foundation/platform/README.md) | [Tahoe `26.7.3`, Golden Gate `27.2.1`](https://support.apple.com/en-us/100100) | Версия машины, а не требование руководства |
| OpenCode CLI V2 | Первый ответ через `opencode run` на `2.4.4` | [`2.4.4`](https://github.com/anomalyco/opencode/releases/tag/v2.4.4) | Проверяйте `command -v opencode` и `opencode --version`: в `PATH` может остаться другой бинарник |
| OpenCode Desktop V2 | `2.4.3` при сверке установки; отдельный ответ из окна приложения подтверждён, версия в прогоне не зафиксирована | [`2.4.4` на сайте](https://opencode.ai/docs/#desktop); [Homebrew cask](https://formulae.brew.sh/cask/opencode-desktop) — `2.4.3` | Указывайте канал установки и фактическую версию |
| LM Studio | Короткий прогон на `0.4.29+2` | [Стабильный `0.4.29+2` для macOS arm64](https://lmstudio.ai/download/latest/darwin/arm64); [бета `0.4.30+1`](https://lmstudio.ai/beta-releases) | Для повтора прогона используйте стабильный канал |
| oMLX в LM Studio | Короткий прогон на `0.7.0` | `0.7.0` по `lms runtime get --list --channel stable omlx` | [Отдельный сервер oMLX `0.8.4`](https://github.com/jundot/omlx/releases/tag/v0.8.4) — не обновление рантайма LM Studio |
| Throne | Проверен уже работающий экземпляр; версия в протоколе не записана | [`1.4.6`](https://github.com/throneproj/Throne/releases/tag/1.4.6) | Повторите установку с нуля и проверьте HTTP-прокси на текущем выпуске |

Дополнительные инструменты нужны только для отдельных сценариев:
например, Docker — для сайта ai-toolchain и учебной сборки, Vale — для пробной
проверки орфографии. Инструменты из плана, например Zed, проверяются
отдельно при подготовке соответствующих глав.
