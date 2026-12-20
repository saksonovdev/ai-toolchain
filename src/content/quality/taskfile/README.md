# Сохраните проверки в Taskfile

Сохраните проверку синтаксиса и оба теста поведения в одном `Taskfile.yml`.
Теперь вы и агент сможете повторять их по имени.

[Оглавление руководства](../../INDEX.md)

## Подготовьте учебный каталог

Оставайтесь в проекте с [проверенной правкой](../../workbench/first-change/README.md#запустите-проверку).
Если начали здесь, [получите файлы](../../README.md#получите-учебные-файлы)
и пройдите [первую правку](../../workbench/first-change/README.md).
Проверьте `task --version`. Если [Task](https://taskfile.dev/installation/)
нет, на Mac с Homebrew установите его: `brew install go-task`.

Убедитесь, что `git status --short` показывает `AM greet.sh` и `?? AGENTS.md`.
Если уже добавили оба учебных файла в рабочую папку, переходите
к проверке без копирования.
Скопируйте тест и [учебный Taskfile](examples/Taskfile.yml), оставив
исправленный скрипт на месте:

```shell
cp -n "$book/src/content/workbench/first-change/scripts/check-greet.sh" .
cp -n "$book/src/content/quality/taskfile/examples/Taskfile.yml" .
cat Taskfile.yml check-greet.sh
```

## Запустите проверку

`-n` сохраняет существующие файлы. Перед запуском сверьте их с книгой.
Проверьте, что `Taskfile.yml` лежит рядом с `greet.sh`: если файла нет,
`task` может найти другой Taskfile в родительской папке.

```shell
task --list
task lint
task test
```

В списке две задачи. `lint` выполняет `sh -n greet.sh` без запуска скрипта.
Даже исходная версия проходит эту проверку, но не приветствует по имени.
`test` запускает `sh check-greet.sh greet.sh`: ожидайте две строки `OK`.
При ошибке исправьте синтаксис или поведение и повторите обе задачи.
Если `test` не видна в списке, проверьте, какой Taskfile вы открыли:
в корне книги `lint` проверяет документацию, а не приветствие.

Теперь [проверьте, что попадёт в коммит](../README.md).
