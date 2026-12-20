# Редакторское ревью Handbook v0.1.0

Здесь фиксируем решения владельца книги. Проверки ИИ, линтеров и сайта
не означают, что владелец принял статью.

Запустите `task docker:dev-mkdocs` из корня репозитория и откройте
ссылку в столбце «Локальное превью». Имена файлов указаны относительно
[`src/content/`](../../../src/content/). Статьи идут в порядке первого
упоминания в [оглавлении](../../../src/content/INDEX.md). Desktop входит в № 5.
Страницы разделов без прямых ссылок из оглавления и авторский README
вынесены в конец.

## Статусы и прогресс

| Статус | Количество |
| --- | ---: |
| 🟢 Принято | 0 |
| 🔵 Исправлено, ожидает повторного ревью | 3 |
| 🟡 На ревью | 1 |
| 🔴 Требует исправлений | 0 |
| ⬜ Не просмотрено | 29 |
| **Всего** | **33** |

При смене статуса обновите строку страницы и счётчики. Сохраняйте номера,
чтобы на замечания можно было ссылаться по номеру страницы. H3 — замечание
владельца о порядке выбора, запуска и подключения одной локальной модели.

## 1. Оглавление и настройка рабочего компьютера

| № | Имя файла MD | Саммари | Локальное превью | Статус ревью |
| --- | --- | --- | --- | --- |
| 1 | [`INDEX.md`](../../../src/content/INDEX.md) | Структура книги, основной маршрут и дополнительные сценарии | [Оглавление](http://127.0.0.1:8001/INDEX/) | 🟡 На ревью |
| 2 | [`foundation/platform/README.md`](../../../src/content/foundation/platform/README.md) | Требования к Mac, проверка характеристик, выбор между локальной и облачной моделью | [Оборудование](http://127.0.0.1:8001/foundation/platform/) | ⬜ |
| 3 | [`foundation/security/README.md`](../../../src/content/foundation/security/README.md) | Границы доступа агента, передача данных, хранение секретов и действия при утечке | [Безопасность](http://127.0.0.1:8001/foundation/security/) | ⬜ |
| 4 | [`foundation/cli-tools/README.md`](../../../src/content/foundation/cli-tools/README.md) | Установка и практическая проверка Git, ripgrep, fd и jq | [CLI-инструменты](http://127.0.0.1:8001/foundation/cli-tools/) | ⬜ |
| 5 | [`workbench/opencode/README.md`](../../../src/content/workbench/opencode/README.md) | Установка OpenCode CLI и Desktop, подключение модели, первый ответ, проверка инструментов | [OpenCode](http://127.0.0.1:8001/workbench/opencode/) | ⬜ |

## 2. Выбор и подключение модели

| № | Имя файла MD | Саммари | Локальное превью | Статус ревью |
| --- | --- | --- | --- | --- |
| 6 | [`practical/llm-subscriptions/README.md`](../../../src/content/practical/llm-subscriptions/README.md) | Облачные подписки, оплата API, OpenCode Go, проверка доступа и расходов | [Облачные подписки](http://127.0.0.1:8001/practical/llm-subscriptions/) | ⬜ |
| 7 | [`models/catalog/README.md`](../../../src/content/models/catalog/README.md) | Выбор между Qwen и Mellum, параметры модели, форматы, квантизация и память | [Выбор модели](http://127.0.0.1:8001/models/catalog/) | 🔵 H3 |
| 8 | [`models/local-inference/README.md`](../../../src/content/models/local-inference/README.md) | Установка LM Studio, загрузка выбранной модели, запуск API и проверка генерации | [LM Studio](http://127.0.0.1:8001/models/local-inference/) | 🔵 H3 |
| 9 | [`models/first-local-answer/README.md`](../../../src/content/models/first-local-answer/README.md) | Подключение выбранной локальной модели к OpenCode и проверка ответа | [Подключение к OpenCode](http://127.0.0.1:8001/models/first-local-answer/) | 🔵 H3 |

## 3. Сетевой доступ

| № | Имя файла MD | Саммари | Локальное превью | Статус ревью |
| --- | --- | --- | --- | --- |
| 10 | [`routing/opencode-proxy/README.md`](../../../src/content/routing/opencode-proxy/README.md) | Настройка HTTP-прокси для CLI и фонового сервера, исключения, проверка и откат | [Прокси OpenCode](http://127.0.0.1:8001/routing/opencode-proxy/) | ⬜ |
| 11 | [`routing/throne/README.md`](../../../src/content/routing/throne/README.md) | Установка Throne, подключение профиля и проверка локального HTTP-прокси | [Throne](http://127.0.0.1:8001/routing/throne/) | ⬜ |

## 4. Дополнительные приложения

| № | Имя файла MD | Саммари | Локальное превью | Статус ревью |
| --- | --- | --- | --- | --- |
| 12 | [`workbench/iterm2/README.md`](../../../src/content/workbench/iterm2/README.md) | Получение команды от ИИ в терминале и её проверка перед выполнением | [iTerm2](http://127.0.0.1:8001/workbench/iterm2/) | ⬜ |
| 13 | [`workbench/zed/README.md`](../../../src/content/workbench/zed/README.md) | Установка Zed, настройка встроенного агента и первый запрос | [Zed](http://127.0.0.1:8001/workbench/zed/) | ⬜ |
| 14 | [`practical/acp/README.md`](../../../src/content/practical/acp/README.md) | Подключение внешнего OpenCode к Zed через протокол ACP | [OpenCode через ACP](http://127.0.0.1:8001/practical/acp/) | ⬜ |
| 15 | [`workbench/hex/README.md`](../../../src/content/workbench/hex/README.md) | Настройка локального распознавания русской речи и диктовки | [Hex](http://127.0.0.1:8001/workbench/hex/) | ⬜ |

## 5. Базовые инструменты в рабочем репозитории

| № | Имя файла MD | Саммари | Локальное превью | Статус ревью |
| --- | --- | --- | --- | --- |
| 16 | [`README.md`](../../../src/content/README.md) | Введение в книгу, выбор точки входа и получение учебных файлов | [Введение](http://127.0.0.1:8001/) | ⬜ |
| 17 | [`workbench/project-instructions/README.md`](../../../src/content/workbench/project-instructions/README.md) | Создание учебного Git-репозитория, назначение `AGENTS.md` и проверка применения инструкций | [Проектные инструкции](http://127.0.0.1:8001/workbench/project-instructions/) | ⬜ |
| 18 | [`workbench/first-change/README.md`](../../../src/content/workbench/first-change/README.md) | Постановка задачи агенту, изменение `greet.sh`, самостоятельное ревью diff и функциональные тесты | [Первое изменение](http://127.0.0.1:8001/workbench/first-change/) | ⬜ |
| 19 | [`quality/taskfile/README.md`](../../../src/content/quality/taskfile/README.md) | Автоматизация проверки синтаксиса и функциональных тестов через Taskfile | [Taskfile](http://127.0.0.1:8001/quality/taskfile/) | ⬜ |
| 20 | [`quality/README.md`](../../../src/content/quality/README.md) | Итоговая проверка учебного проекта, подготовка индекса Git и поиск секретов | [Подготовка к коммиту](http://127.0.0.1:8001/quality/) | ⬜ |
| 21 | [`quality/linters/README.md`](../../../src/content/quality/linters/README.md) | Выбор и применение линтеров для Markdown, YAML, Shell и Dockerfile | [Линтеры](http://127.0.0.1:8001/quality/linters/) | ⬜ |
| 22 | [`quality/hooks/README.md`](../../../src/content/quality/hooks/README.md) | Настройка Git-хуков, автоматизация проверок и сканирование истории через Gitleaks | [Хуки и Gitleaks](http://127.0.0.1:8001/quality/hooks/) | ⬜ |

## 6. Дополнительные инструменты проекта

| № | Имя файла MD | Саммари | Локальное превью | Статус ревью |
| --- | --- | --- | --- | --- |
| 23 | [`quality/docker/README.md`](../../../src/content/quality/docker/README.md) | Сборка учебного Docker-образа, запуск контейнера и проверка результата | [Docker](http://127.0.0.1:8001/quality/docker/) | ⬜ |
| 24 | [`integrations/github-cli/README.md`](../../../src/content/integrations/github-cli/README.md) | Получение задачи из публичного или приватного репозитория GitHub | [GitHub](http://127.0.0.1:8001/integrations/github-cli/) | ⬜ |
| 25 | [`integrations/telegram-cli/README.md`](../../../src/content/integrations/telegram-cli/README.md) | Проверка учебного JSON и чтение сообщения через Telegram-бота | [Telegram](http://127.0.0.1:8001/integrations/telegram-cli/) | ⬜ |
| 26 | [`practical/mcp-skills/README.md`](../../../src/content/practical/mcp-skills/README.md) | Создание локального MCP-инструмента, его подключение к OpenCode и применение проектного скилла | [MCP и скиллы](http://127.0.0.1:8001/practical/mcp-skills/) | ⬜ |

## 7. Навигационные страницы разделов

| № | Имя файла MD | Саммари | Локальное превью | Статус ревью |
| --- | --- | --- | --- | --- |
| 27 | [`foundation/README.md`](../../../src/content/foundation/README.md) | Навигация по подготовке рабочего места | [Подготовка](http://127.0.0.1:8001/foundation/) | ⬜ |
| 28 | [`models/README.md`](../../../src/content/models/README.md) | Последовательность работы с локальными моделями | [Локальные модели](http://127.0.0.1:8001/models/) | ⬜ |
| 29 | [`routing/README.md`](../../../src/content/routing/README.md) | Выбор сценария настройки сетевого доступа | [Сетевой доступ](http://127.0.0.1:8001/routing/) | ⬜ |
| 30 | [`workbench/README.md`](../../../src/content/workbench/README.md) | Навигация по учебному проекту и работе с агентом | [Работа с агентом](http://127.0.0.1:8001/workbench/) | ⬜ |
| 31 | [`practical/README.md`](../../../src/content/practical/README.md) | Выбор дополнительных практических упражнений OpenCode | [Практика](http://127.0.0.1:8001/practical/) | ⬜ |
| 32 | [`integrations/README.md`](../../../src/content/integrations/README.md) | Выбор внешнего источника данных для агента | [Интеграции](http://127.0.0.1:8001/integrations/) | ⬜ |

## 8. Авторская документация

| № | Имя файла MD | Саммари | Локальное превью | Статус ревью |
| --- | --- | --- | --- | --- |
| 33 | `../../README.md` | Вход в проект и статус выпуска | Markdown | ⬜ |
