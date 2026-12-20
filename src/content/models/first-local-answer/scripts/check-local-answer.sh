#!/bin/sh

set -eu

case "${1-qwen}:$#" in
qwen:0 | qwen:1)
  model_id=qwen2.5-1.5b-instruct
  format=gguf
  quantization=Q4_K_M
  ;;
mellum:1)
  model_id=mellum2.1-12b-a2.5b-thinking
  format=mlx
  quantization=6bit
  ;;
*)
  printf 'Использование: sh check-local-answer.sh [qwen|mellum]\n' >&2
  exit 2
  ;;
esac
model=lmstudio/$model_id
for tool in opencode curl jq; do
  if ! command -v "$tool" >/dev/null 2>&1; then
    printf 'Не найдена команда %s.\n' "$tool" >&2
    exit 1
  fi
done
cli=$(command -v opencode)
case $cli in
/*) ;;
*)
  printf 'OpenCode должен быть доступен через абсолютный путь в PATH.\n' >&2
  exit 1
  ;;
esac

if [ "$(uname -s)" != Darwin ] ||
  [ ! -x /Library ] ||
  [ ! -x '/Library/Application Support' ] ||
  [ -e '/Library/Application Support/opencode' ] ||
  [ -L '/Library/Application Support/opencode' ] ||
  [ -e '/Library/Managed Preferences' ] ||
  [ -L '/Library/Managed Preferences' ]; then
  printf 'Не удалось исключить системные настройки OpenCode. Проверка остановлена.\n' >&2
  exit 1
fi

tmp_root=$(cd "${TMPDIR:-/tmp}" && pwd -P)
scratch=$(mktemp -d "$tmp_root/opencode-local.XXXXXX")
trap 'rm -rf -- "$scratch"' EXIT

# OpenCode ищет настройки проекта вплоть до корня файловой системы.
parent=$tmp_root
while :; do
  if [ ! -x "$parent" ]; then
    printf 'Не удалось проверить родительский каталог временных файлов.\n' >&2
    exit 1
  fi
  for name in opencode.json opencode.jsonc .opencode AGENTS.md .agents .git; do
    if [ -e "$parent/$name" ] || [ -L "$parent/$name" ]; then
      printf 'Временный каталог наследует настройки проекта. Выберите другой TMPDIR.\n' >&2
      exit 1
    fi
  done
  [ "$parent" != / ] || break
  parent=$(dirname "$parent")
done

if ! inventory=$(curl -q --noproxy '*' -fsS --max-time 10 \
  http://127.0.0.1:1234/api/v1/models); then
  printf 'Проверьте адрес и условия доступа к локальному API LM Studio.\n' >&2
  exit 1
fi
if ! printf '%s\n' "$inventory" | jq -e --arg id "$model_id" \
  --arg format "$format" --arg quantization "$quantization" '
  any(.models[] | select(.type == "llm" and .key == $id
      and .format == $format and .quantization.name == $quantization) | .loaded_instances[]?; .id == $id)
' >/dev/null; then
  printf 'Сначала загрузите %s (%s %s) в LM Studio.\n' "$model_id" "$format" "$quantization" >&2
  exit 1
fi

mkdir "$scratch/home" "$scratch/work" "$scratch/tmp"
cd "$scratch/work"
cat >opencode.json <<'JSON'
{
  "$schema": "https://opencode.ai/config.json",
  "providers": {"lmstudio": {"settings": {"baseURL": "http://127.0.0.1:1234/v1"}}},
  "permissions": [{"action": "*", "resource": "*", "effect": "deny"}],
  "agents": {
    "local-smoke": {
      "mode": "primary",
      "description": "Text-only local test",
      "prompt": "Return only the requested marker. Do not call tools."
    }
  }
}
JSON

run_cli() {
  env -i HOME="$scratch/home" TMPDIR="$scratch/tmp" \
    XDG_CONFIG_HOME="$scratch/home/config" XDG_DATA_HOME="$scratch/home/data" \
    XDG_CACHE_HOME="$scratch/home/cache" PATH="$PATH" TERM=dumb \
    NO_PROXY=127.0.0.1,localhost,::1 no_proxy=127.0.0.1,localhost,::1 \
    "$cli" --standalone "$@"
}

if ! run_cli models >"$scratch/models" || ! grep -Fxq "$model" "$scratch/models"; then
  printf 'OpenCode не обнаружил модель %s.\n' "$model" >&2
  exit 1
fi

run_cli run --archived --agent local-smoke --model "$model" --format json \
  'Reply with exactly OPEN_CODE_LOCAL_OK.' </dev/null >"$scratch/events"

if ! jq -es '
  all(.[]; (.type | type == "string") and (.type != "error") and (.type | contains("tool") | not))
  and ([.[] | select(.type == "text") | .part.text]
    | all(.[]; type == "string") and join("") == "OPEN_CODE_LOCAL_OK")
' "$scratch/events" >/dev/null; then
  printf 'OpenCode не вернул ожидаемый текстовый ответ.\n' >&2
  exit 1
fi
printf 'OPEN_CODE_LOCAL_OK\n'
