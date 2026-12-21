# Проверки проекта

Из корня запустите [проверки OpenSpec и Markdown](task.md).
Проверки ниже запускаются отдельно.

Для пробной проверки русской орфографии в публичных статьях установите
[Vale](https://vale.sh/) и запустите:

```shell
task vale:dictionary:install
task vale:prose:lint
```

Первая команда скачивает словарь LibreOffice и сверяет SHA-256.
Вторая проверяет только Markdown в `src/content/`. Это пилот: технические
термины могут давать ложные срабатывания. Задача не входит в `task lint`
и не заменяет вычитку.

`task docker:engine:check` проверяет активный локальный движок Docker и Buildx.
Она не входит в `task lint` и не собирает образы. Учебная сборка из
[главы о Docker](../../src/content/quality/docker/README.md) не связана
с запуском сайта ai-toolchain.

Перед коммитом проверьте [индекс и Git-хук](gitleaks.md).
