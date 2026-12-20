# Как установить LM Studio и запустить модель

Запустите [выбранную модель](../catalog/README.md) на Mac и проверьте
её ответ без OpenCode. Так вы отличите ошибку запуска модели от ошибки
подключения клиента.

[Оглавление руководства](../../INDEX.md)

## Подготовьте LM Studio

Сверьте [требования к Mac][requirements], установите [LM Studio][download]
и откройте приложение. В новом терминале выполните `lms --help`.
Если команды нет, [настройте CLI][cli]. Для запроса понадобится `curl`.

Проверьте доступные движки, модели на диске и в памяти:

```shell
lms runtime ls
lms ls --llm --variants
lms ps --json
```

## Скачайте одну модель

Выполните **один** из двух блоков. Если нужный файл уже на диске,
выполните только первую строку блока. Оставайтесь в этом терминале:
переменная `model` хранит имя модели.

### Qwen для первого подключения

Нужны llama.cpp и файл GGUF с квантизацией `Q4_K_M`.

```shell
model=qwen2.5-1.5b-instruct
lms get --gguf --yes \
  'https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct-GGUF/resolve/main/qwen2.5-1.5b-instruct-q4_k_m.gguf'
```

### Mellum для генерации кода

Нужны oMLX `0.7.0` и Thinking MLX 6-bit.

```shell
model=mellum2.1-12b-a2.5b-thinking
lms get --mlx 'https://huggingface.co/mlx-community/Mellum2.1-12B-A2.5B-Thinking-6bit'
```

## Загрузите модель в память

Повторите `lms ls --llm --variants` и `lms ps --json`. Если под именем
`$model` уже загружена нужная модель, переходите к API. Если имя занято
другой моделью или выбор неоднозначен, остановитесь.

Загрузите модель с контекстом 4 096 токенов и одним запросом за раз.
После 300 секунд простоя LM Studio выгрузит её:

```shell
lms load "${model:?}" --context-length 4096 --parallel 1 \
  --identifier "$model" --ttl 300
```

Если памяти недостаточно, закройте ненужные приложения или выберите
меньшую модель. Оценка `0 Bytes` не гарантирует, что модель поместится.
Не ослабляйте защиту памяти.

## Запустите локальный API

Проверьте `lms server status`. Только если сервер остановлен и порт
`1234` свободен, выполните:

```shell
lms server start --bind 127.0.0.1 --port 1234
```

В LM Studio убедитесь, что сервер слушает `127.0.0.1:1234`, доступ из сети
выключен и локальные запросы без токена разрешены. Иначе остановитесь.
Не отключайте авторизацию и не перезапускайте действующий сервер.

## Проверьте ответ

<!-- markdownlint-disable MD013 -->

```shell
curl -q --noproxy '*' -fsS --max-time 60 \
  -H 'Content-Type: application/json' \
  --data-binary @- http://127.0.0.1:1234/api/v1/chat <<JSON
{
  "model": "${model:?}",
  "input": "Write a Python function add(a, b) that returns their sum. Return only the function.",
  "temperature": 0,
  "max_output_tokens": 256,
  "stream": false,
  "store": false
}
JSON
```

<!-- markdownlint-enable MD013 -->

В ответе найдите функцию `add(a, b)` с `return a + b`. Если запроса
нет в журнале LM Studio, проверьте `lms server status`. Если модель
выгрузилась, повторите `lms load`.

Оставьте сервер и модель работающими, чтобы
[подключить OpenCode](../first-local-answer/README.md).

## После работы

Выгружайте только модель, которую загрузили сами: `lms unload "${model:?}"`.
Если сами запустили сервер и он больше не нужен, выполните `lms server stop`.
Файлы модели останутся на диске.

[download]: https://lmstudio.ai/download
[requirements]: https://lmstudio.ai/docs/app/system-requirements
[cli]: https://lmstudio.ai/docs/cli
