#!/usr/bin/env bash

set +x
set +a
unset token
set -eu
set -o pipefail

if [[ $# != 1 || ! $1 =~ ^[0-9]+$ || ! -t 0 ]]; then
  printf 'В своём терминале укажите числовой ID приватного чата.\n' >&2
  exit 2
fi
chat=$1
script_dir=$(cd -- "$(dirname -- "$0")" && pwd)

token=''
IFS= read -r -s -p 'Токен тестового бота: ' token
printf '\n' >&2
if [[ ! $token =~ ^[0-9]+:[A-Za-z0-9_-]+$ ]]; then
  printf 'Неверный формат токена бота.\n' >&2
  exit 2
fi

if ! result=$(
  printf 'url = "https://api.telegram.org/bot%s/getUpdates?limit=1&timeout=0"\n' "$token" |
    curl -q --proto '=https' --fail --silent --max-time 20 --config - 2>/dev/null |
    sh "$script_dir/check-update.sh" "$chat"
); then
  printf 'Не удалось подтвердить учебное обновление Telegram.\n' >&2
  exit 1
fi
unset token
printf '%s\n' "$result"
