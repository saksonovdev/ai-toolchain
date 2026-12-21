# Проверьте изменённые файлы линтерами

Выберите проверки по типу изменённых файлов. Линтеры читают рабочие
версии, не индекс, и в этих примерах ничего не переписывают.

[Оглавление руководства](../../INDEX.md)

Для самостоятельных примеров [получите файлы](../../README.md#получите-учебные-файлы)
и откройте корень книги в отдельном терминале. Для своего проекта
подставьте пути к изменённым файлам. Пропускайте только неприменимые
проверки. Если команда не запустилась, исправьте причину и повторите её.

## Подготовьте применимые инструменты

Для Markdown нужны Node.js 22 LTS (от 22.20), npm и `npx`.
При пустом кэше `npx` скачает CLI из npm без глобальной установки.
Остальные инструменты добавьте в `PATH`.

| Вход | Инструмент | Проверка версии |
| --- | --- | --- |
| Markdown | [markdownlint-cli2 0.18.1](https://www.npmjs.com/package/markdownlint-cli2/v/0.18.1) | Заголовок вывода |
| YAML | [yamllint 1.38.0](https://pypi.org/project/yamllint/1.38.0/) | `yamllint --version` |
| Shell | [shfmt 3.15.0](https://github.com/mvdan/sh/releases/tag/v3.15.0) | `shfmt --version` |
| Shell | [ShellCheck 0.12.0](https://github.com/koalaman/shellcheck/releases/tag/v0.12.0) | `shellcheck --version` |
| Dockerfile | [Hadolint 2.15.1](https://github.com/hadolint/hadolint/releases/tag/v2.15.1) | `hadolint --version` |

## Проверьте Markdown

```shell
npx --yes markdownlint-cli2@0.18.1 src/content/quality/linters/README.md
```

Ожидайте `Summary: 0 error(s)` и код `0`. Линтер проверяет оформление,
например уровни заголовков, но не ссылки и команды. Для всех статей
и корневых Markdown-файлов книги используйте `task markdown:files:lint`.

## Проверьте YAML

На [конфигурации Hadolint](config/hadolint.yaml) проверьте синтаксис,
отступы и повторяющиеся ключи. `-d` явно задаёт правила.

```shell
yamllint -d '{extends: default}' src/content/quality/linters/config/hadolint.yaml
```

Ожидайте код `0` без замечаний. Это не проверка схемы приложения.

## Проверьте форматирование и ошибки в shell-скрипте

На [отдельном примере](examples/greet.sh) для POSIX `sh` проверьте
форматирование и ошибки вроде пропущенных кавычек:

```shell
shfmt -ln posix -i 2 -d src/content/quality/linters/examples/greet.sh
shellcheck --norc src/content/quality/linters/examples/greet.sh
```

Ожидайте код `0` без вывода. Иначе изучите разницу `shfmt` или правило
`SC…` ShellCheck. Обе команды проверяют текст, не выполняя скрипт.

## Проверьте Dockerfile

Передайте Hadolint [учебный Dockerfile](examples/Dockerfile) и конфигурацию
без исключений:

```shell
hadolint --config src/content/quality/linters/config/hadolint.yaml \
  src/content/quality/linters/examples/Dockerfile
```

Ожидайте код `0` без замечаний. При ошибке разберите правило `DL…` или `SC…`
и повторите проверку. Если изменение входит в образ, отдельно
[проверьте сборку и запуск](../docker/README.md).

[Вернуться к итоговой проверке](../README.md#проверьте-индекс).
