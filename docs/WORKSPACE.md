# Автономная разработка на новом Mac

Для `saksonovdev/ai-toolchain` нужен один клон. Выполните
`task workspace:environment:bootstrap` из его корня. После установки работает только
наблюдение. Запуск разработки разрешает владелец отдельной командой
`task workspace:automation:start` после проверки и остановки прежнего исполнителя.
Если нужен только сайт, достаточно [инструкции для читателя](../README.md).

## 1. Установите инструменты

Понадобятся macOS, учётная запись с доступом к Keychain, GitHub Apps
проекта и доступ к модели. Для установки Command Line Tools выполните
`xcode-select --install`, если `xcode-select -p` не находит инструменты.
Установите [Homebrew](https://brew.sh/), выполните его инструкции для `PATH`.
В новом терминале:

```sh
brew install git go-task node@22 python ripgrep fd jq prek gitleaks \
  shellcheck shfmt yamllint hadolint anomalyco/tap/opencode-v2
export PATH="$(brew --prefix node@22)/bin:$PATH"
task --version
node --version
python3 --version
opencode --version
```

Для проверок сайта установите и запустите Docker Desktop, проверьте
`docker info`. OpenCode Desktop необязателен. Требуются Task от 3.39,
Node.js 22 от 22.20, npm и доступ к реестру. См. [окружение](tools/environment.md).
Сохраните путь к Node.js в профиле оболочки. Процесс OpenCode должен
видеть те же бинарники и переменные прокси, что и терминал. Настраивайте
`HTTP_PROXY`, `HTTPS_PROXY`, `NO_PROXY` и строчные варианты только при
необходимости. Для локального сервиса исключите `localhost,127.0.0.1`.

## 2. Создайте основной клон

Выберите новый каталог. Если имя занято, сначала проверьте историю,
незакоммиченные файлы и `.local/`. Не заменяйте существующее дерево.

```sh
mkdir -p "$HOME/projects/gh/saksonovdev/ai-toolbox_workspace"
cd "$HOME/projects/gh/saksonovdev/ai-toolbox_workspace"
git clone --branch main https://github.com/saksonovdev/ai-toolchain.git
cd ai-toolchain
git status --short --branch
git remote get-url origin
git log -1 --oneline
unset AGENT_WORK AGENT_REPO_ID
```

Проверьте SHA по защищённой `main` на GitHub до запуска кода.
В результате получится такая структура:

```text
ai-toolbox_workspace/
├── ai-toolchain/                   # main, доверенный CLI, Git-хук, журналы
└── ai-toolchain.worktrees/         # создаётся установщиком
    └── ai-<номер>/                 # появляется при запуске задачи
```

Не нужно создавать дополнительные клоны, родительский `AGENTS.md` или
диспетчер за пределами проекта. Отдельная цель `ai-toolchain_sandbox`
нужна только для разработки и проверки GitHub CLI. Не подключайте к ней
таймер основного проекта.

## 3. Авторизуйте OpenCode и подготовьте GitHub Apps

Запускайте команды в основном клоне. Если провайдер уже подключён,
пропустите `login`. Выберите провайдера и модель, которой разрешена
работа с проектом. Проверьте ответ в новой сессии:

```sh
opencode auth login
opencode auth list
opencode service status
opencode run 'Без инструментов и без изменения файлов ответь WORKSPACE_OK'
task workspace:environment:check
```

Ожидайте `WORKSPACE_OK` и `status: ok`. Отдельная авторизация модели
для каждого агента не нужна. Не включайте автоматическое разрешение
команд. Убедитесь, что используемая версия OpenCode V2 поддерживает
`opencode api` и Automations. Интерфейс проверялся на V2.5.1.

Владелец проверяет в GitHub установки двух приватных Apps для выбранного
репозитория, защиту `main`, разрешённый rebase merge и обязательные
источники `lint` и `code-review`. См. [матрицу прав](tools/github.md#подключение).
Для нового Mac выпустите по новому ключу каждой существующей App.
Запишите App ID и пути к двум PEM вне репозитория. Сами ключи
не вставляйте в чат или в аргументы команд. Доступ личной сессии `gh`,
Touch ID и пользовательская App для обработки очереди не требуются.

## 4. Подготовьте рабочее место

```sh
task workspace:environment:bootstrap
```

При первом запуске подтвердите `saksonovdev/ai-toolchain` (публичный
репозиторий `1483171763`), укажите новую локальную метку Mac, App ID
и путь к ключу для каждой роли. Разрешите доступ к Keychain только
ожидаемому процессу. При ошибке исправьте причину и повторите шаг.
Существующие хук, скиллы, ключи и журналы не заменяются.

| Отдельная команда | Что делает |
| --- | --- |
| `task workspace:environment:install` | Готовит каталог деревьев, хук и скиллы |
| `task workspace:apps:connect` | Подключает или проверяет GitHub Apps |
| `task workspace:checkout:verify` | Сверяет `main`, хук, попытку и очередь |
| `task workspace:agents:setup` | Создаёт Scheduler, PlanAgent и ReleaseAgent |
| `task workspace:automation:setup` | Создаёт таймер с интервалом 15 минут |
| `task workspace:automation:status` | Сессии, таймер, `enabled` и попытка |

`active` у таймера с `enabled: false` означает наблюдение. Контрольный
такт можно запустить в OpenCode Automations вручную. В первый такт и при
смене SHA PlanAgent сверяет OpenSpec с задачами и PR, ReleaseAgent
оценивает выпуск. Обе роли работают только на чтение. Автоматическая
публикация предложений пока не включена. Scheduler получает поручение
на разработку только после включения и при наличии кандидата.
Если уже есть действующий таймер с тем же именем без локальной привязки,
сверьте его вручную. Не восстанавливайте ID с другого компьютера.

Для Telegram отдельно выполните следующие команды при необходимости:

```sh
task tg:bots:connect
task tg:bots:setup TGBOT=@example_bot CHANNELS=@example_channel
task tg:bots:status
```

Замените примеры своими именами. Токен введите в скрытом приглашении.
Повторите настройку для нужных пар ботов и каналов. См. [Telegram](tools/telegram.md).
Это не даёт разрешения публиковать анонсы.

## 5. Проверьте и передайте очередь

```sh
task skills:project:list
task lint
python3 -B -m unittest discover -s hack/tests
task gitleaks:history:scan
task agent:checkout:verify
task agent:attempt:status
task agent:issue:select
task workspace:automation:status
```

Ожидайте чистую `main`, `idle` и `empty` либо `preview` с правильным
номером. `preview` ничего не запускает. Сверьте работу каждой роли
и права проверки и слияния по [инструкции GitHub](tools/github.md).
См. [проверки перед включением](AUTOMATION.md#подключить-таймер).
До запуска скриптов таймер через системный Python сверяет SHA и защиту
`main` по публичному API GitHub без токена. При недоступности API или
расхождении такт завершается до обращения к Keychain. При `403` проверьте
лимит и время сброса. Не заменяйте Apps личным токеном.

1. На старом Mac выполните `task workspace:automation:stop` или приостановите
   прежний таймер в OpenCode Automations. Дождитесь завершения активной
   сессии и проверьте `task agent:attempt:status`, открытые PR, ветки,
   незакоммиченные файлы и результаты CI. Блокировки разных машин независимы.
2. При `pending` или незавершённом PR закончите сверку на старом Mac.
   Не копируйте `.local/`, виртуальные окружения или Keychain в новый клон.
   Журналы публикации и ревью нужны до завершения соответствующих задач.
3. На новом Mac убедитесь, что `main` актуальна. Повторите проверку, затем
   выполните `task workspace:automation:start` в терминале и введите `start 1483171763`.
   Команда включит обработку очереди. Выполните `task workspace:automation:status`:
   ожидайте `active`, `enabled: true`. Оставьте Mac включённым с доступом
   к сети, сервису OpenCode и разблокированной связке ключей.
4. Для проверки выберите одну реальную задачу. Владелец ставит 🚀
   на самом issue или метку `agent:ready`. В следующем такте Scheduler
   проверяет обсуждение и запускает `task workspace:issue:run` для одной задачи.
   Сверьте `git worktree list`, сессию `queue #…`, новый PR, независимое
   ревью, CI и итоговый SHA. Не подтверждайте результат заранее.

## 6. Остановка и восстановление

`task workspace:automation:stop` запрещает новые запуски и останавливает таймер,
но не прерывает работающего агента. Если команда недоступна, остановите
таймер через OpenCode Automations. `task workspace:automation:start` возобновляет
его после повторной проверки. Когда опубликован обычный `v0.1.0`
и нет открытых issues, таймер приостанавливается.

Если попытка не завершилась, сверьте её ID с сессией, деревом,
публикациями и GitHub по [правилам восстановления](tools/github.md#восстановление-после-прерывания).
Только после ручной сверки вызовите `task workspace:attempt:acknowledge`
и введите `confirm` и точный ID через пробел. Команда не удаляет деревья
и не завершает работу над открытым PR. Не перезаписывайте старое дерево
при повторной попытке. При ошибке подключения OpenCode проверьте сессии,
расписание и локальный `.local/config/workspace/manifest.json`.
Не редактируйте журнал вручную.
