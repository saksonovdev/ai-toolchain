# Защита репозитория от секретов

Добавьте в `PATH` Task и [`prek`](https://prek.j178.dev/) или
[`pre-commit`](https://pre-commit.com/). Если Gitleaks ещё не установлен,
на macOS с Homebrew запустите `task gitleaks:cli:install`. Команда
выполняет `brew install gitleaks` и меняет окружение Homebrew. Если
используете другой способ установки, добавьте сканер в `PATH`.
Установка хука и сканирование не устанавливают Gitleaks.

```shell
task markdown:files:lint
task githooks:precommit:install
task gitleaks:index:scan
task gitleaks:history:scan
```

До установки хука добавьте в `PATH` `yamllint`, `shellcheck`, `shfmt`
и `hadolint`. На macOS с Homebrew: `brew install yamllint shellcheck shfmt hadolint`.
`task markdown:files:lint` проверяет Markdown и готовит кэш npm. Хук
использует этот кэш без сети; если он отсутствует, повторите задачу.

`githooks:precommit:install` выбирает `prek`, а если его нет в `PATH` — `pre-commit`.
Задача устанавливает хук `pre-commit` в локальный Git-каталог хуков.
Она не заменяет существующий хук и отказывает при настроенном
`core.hooksPath`. В linked worktree этот каталог может быть общим для
нескольких рабочих деревьев. Чтобы снять установленный этим способом хук,
запустите `prek uninstall --hook-type pre-commit` или
`pre-commit uninstall --hook-type pre-commit` — тем же инструментом,
которым его установили.

`gitleaks:index:scan` проверяет только изменения, добавленные через `git add`.
Хук запускает эту же команду перед коммитом. `gitleaks:history:scan` проверяет
историю, достижимую из `HEAD`, и требует копию с полной историей. Запускайте её
перед первым push из ветки, которую собираетесь опубликовать. Проверки
не выводят найденные значения. Они не заменяют ревью перед публикацией.
Добавляйте в [`.gitleaksignore`](../../.gitleaksignore) только точные отпечатки
подтверждённых ложных срабатываний после ревью.

Хук также проверяет изменённые Markdown, YAML, shell и Dockerfile.
Проверки не правят файлы. Сборка Docker и `task vale:prose:lint` в хук не входят.
