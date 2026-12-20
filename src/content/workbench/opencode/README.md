# Первый ответ в OpenCode CLI

Для упражнений нужен OpenCode V2 в терминале macOS. Получите первый
ответ и проверьте, видит ли агент [четыре команды][cli-tools].

[Оглавление руководства][toc]

## Установка на macOS

Если `opencode --version` показывает версию 2.x, [подключите модель](#подключение-модели).
Для установки выберите один способ.

**Через [Homebrew](https://brew.sh/)** по [инструкции OpenCode][install]:

```shell
brew install anomalyco/tap/opencode-v2
opencode --version
```

**Через npm** при установленном Node.js — во временную папку.
Команды меняют `PATH` только в текущем терминале:

```shell
cli_dir=$(mktemp -d) &&
  npm install --prefix "$cli_dir" @opencode/cli@2.4.4 &&
  export PATH="$cli_dir/node_modules/.bin:$PATH" &&
  opencode --version
```

После установки через npm ожидайте `2.4.4`. Продолжайте в том же терминале.

## Подключение модели

1. Создайте пустой каталог вне проекта. [Проверьте границы доступа][data]:
   даже бесплатная облачная модель получает запрос и контекст клиента.
2. В терминале перейдите в этот каталог и запустите `opencode`.
3. Откройте `/models`. Выберите модель с поддержкой инструментов, например
   [бесплатную модель OpenCode][free-models]. Список и лимиты меняются.
4. При необходимости подключите провайдера через `/connect` и выберите
   его модель. Вводите ключ только в поле подключения.
5. Отправьте запрос без вложений:

```text
Ответь только маркером OPEN_CODE_OK. Не используй инструменты.
```

Если агент ответил `OPEN_CODE_OK` без вызова инструментов,
[проверьте команды](#проверка-cli-инструментов-из-агента).

### Если модель недоступна

- Для облака [сравните подписки][subscriptions], если нужен платный доступ.
- Для работы без облака [выберите локальную модель][local]. Если она уже
  запущена в LM Studio, [подключите её к OpenCode][connect-local].
- Если нужен HTTP-прокси, используйте свой или [Throne][proxy-example].
  Настройте [отдельный процесс CLI][cli-proxy] или
  [общий сервер CLI и Desktop][service-proxy].

Вернитесь к пробному запросу в выбранном клиенте.

## Проверка CLI-инструментов из агента

После первого ответа [проверьте разрешения на пробном файле][permissions].
Затем попросите агента найти команды. Перед подтверждением сверьте
команду в запросе на выполнение с примером:

```text
Выполни через инструмент терминала только эту команду и покажи её вывод.
Не устанавливай программы и не меняй файлы.

for tool in git rg fd jq; do
  command -v "$tool" || printf 'Не найден: %s\n' "$tool"
done
```

Смотрите вывод инструмента, а не пересказ агента. Если команда не найдена,
сравните `PATH` терминала и оболочки на сервере OpenCode. Они могут
отличаться. Повторите проверку в каждом нужном режиме запуска.

Получили `OPEN_CODE_OK` и четыре пути? [Подготовьте учебный проект
и задайте правила в `AGENTS.md`][project-rules].

## Установка OpenCode Desktop

Для чата в отдельном приложении [скачайте OpenCode Desktop][desktop-download]
для своего Mac (Apple Silicon или Intel) и установите его.
Откройте пустую папку как проект, выберите модель в поле ввода и
[повторите пробный запрос](#подключение-модели) в новом чате.
Для работы с [учебным проектом][project-rules] вернитесь в CLI.

[install]: https://opencode.ai/docs/#cli
[desktop-download]: https://opencode.ai/download
[free-models]: https://opencode.ai/docs/models#free-models
[data]: ../../foundation/security/README.md
[permissions]: ../../foundation/security/README.md#после-установки-агента
[cli-tools]: ../../foundation/cli-tools/README.md
[project-rules]: ../project-instructions/README.md
[local]: ../../models/catalog/README.md
[connect-local]: ../../models/first-local-answer/README.md
[subscriptions]: ../../practical/llm-subscriptions/README.md
[proxy-example]: ../../routing/throne/README.md
[cli-proxy]: ../../routing/opencode-proxy/README.md#отдельный-процесс-cli
[service-proxy]: ../../routing/opencode-proxy/README.md#фоновый-сервер-cli-и-desktop
[toc]: ../../INDEX.md
