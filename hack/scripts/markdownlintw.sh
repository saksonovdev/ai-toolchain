#!/bin/sh

set -eu

version=0.18.1
if [ "${1-}" = --staged-files ]; then
  shift
  [ "$#" -gt 0 ] || exit 0
  # Resolve the warm-cache CLI first: npx can expand filename arguments itself.
  if ! cli=$(npx --offline --no "--package=markdownlint-cli2@$version" \
    -c 'command -v markdownlint-cli2'); then
    printf '%s\n' 'Не удалось запустить Markdown-линтер офлайн. Выполните task lint.' >&2
    exit 1
  fi
  case "$cli" in
  /*) ;;
  *)
    printf '%s\n' 'Не найден путь к Markdown-линтеру. Выполните task lint.' >&2
    exit 1
    ;;
  esac
  # A colon tells markdownlint-cli2 to read the exact path instead of a glob.
  for file; do
    shift
    set -- "$@" ":./${file#./}"
  done
  exec "$cli" "$@"
fi

exec npx --yes "markdownlint-cli2@$version" "$@"
