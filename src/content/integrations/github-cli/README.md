# Чтение одной задачи GitHub

Получите номер, состояние и ссылку на задачу GitHub. Для публичного
репозитория достаточно `curl`, `jq` и доступа к GitHub.

[Оглавление руководства](../../INDEX.md)

## Прочитайте публичную задачу

`curl -q` игнорирует `.curlrc`. Фильтр `jq` исключает pull request,
который API тоже может вернуть как задачу (issue).

```shell
issue=$(curl -q -fsS --max-time 20 \
  -H 'Accept: application/vnd.github+json' \
  -H 'X-GitHub-Api-Version: 2026-03-10' \
  https://api.github.com/repos/cli/cli/issues/13118) &&
  printf '%s\n' "$issue" |
  jq -e 'select(.number == 13118 and (has("pull_request") | not))
    | select(.html_url == "https://github.com/cli/cli/issues/13118")
    | select(.state == "open" or .state == "closed")
    | {number, state, html_url}'
```

Ожидайте номер `13118` и ссылку из фильтра. Поле `state` показывает,
открыта задача (`open`) или закрыта (`closed`). Закрытую задачу
в публичном репозитории тоже можно прочитать без токена.
При ошибке не передавайте результат агенту.

## Если репозиторий приватный

Для своего учебного репозитория понадобятся Bash, `jq` и
[GitHub CLI](https://cli.github.com/). Проверьте `gh --version`.
[Получите учебные файлы](../../README.md#получите-учебные-файлы)
и сохраните абсолютный путь к книге в `book`.

С разрешения владельца создайте краткосрочный [fine-grained PAT][pat].
В разделе **Only select repositories** выберите один репозиторий. Права
для [чтения issue][issues] — **Issues: read** и обязательное
**Metadata: read**. Токен действует на репозиторий, а не только на одну
задачу.

[Скрипт](scripts/read-github-issue.sh) использует отдельный каталог
настроек `gh`. Если скачали только скрипт, укажите его абсолютный путь
в `script` вместо первой строки. Проверьте содержимое файла перед
запуском. Подставьте владельца, репозиторий и номер. Введите токен
только по запросу в терминале без отображения, не в чате и не как
аргумент команды.

```shell
script="$book/src/content/integrations/github-cli/scripts/read-github-issue.sh"
bash "$script" OWNER REPO NUMBER
```

Проверьте, что URL и номер относятся к выбранной задаче. Если агенту
разрешено видеть данные, передайте ему только нужные поля, а не токен
или полный ответ API.

Вернитесь к [выбору инструментов](../../INDEX.md#дополнительные-инструменты-проекта).

[pat]: https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens#creating-a-fine-grained-personal-access-token
[issues]: https://docs.github.com/en/rest/issues/issues#get-an-issue
