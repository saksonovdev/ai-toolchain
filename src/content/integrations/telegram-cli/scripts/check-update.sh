#!/bin/sh

set -eu

if [ "$#" -ne 1 ]; then
  printf 'Укажите ID учебного приватного чата.\n' >&2
  exit 2
fi

case "$1" in
'' | *[!0-9]*)
  printf 'ID приватного чата должен быть числом.\n' >&2
  exit 2
  ;;
esac

if ! jq -se --arg chat "$1" '
  length == 1 and (.[0] |
    .ok == true and (.result | type == "array" and length == 1)
    and .result[0].message.chat.type == "private"
    and (.result[0].message.chat.id | type == "number")
    and (.result[0].message.chat.id | tostring) == $chat
    and .result[0].message.text == "/start telegram-demo")
' >/dev/null 2>&1; then
  printf 'Обновление не совпало с учебным сценарием.\n' >&2
  exit 1
fi

printf 'Telegram fixture OK\n'
