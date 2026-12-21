#!/bin/sh
# Точка входа таймера. Берём CLI из отдельной доверенной копии.
set -eu

if [ "$#" -lt 3 ]; then
  echo 'Укажите действие агента, абсолютный путь к рабочей копии и ID репозитория.' >&2
  exit 2
fi
action=$1
shift
for directory in "$0" "$1"; do
  case "$directory" in
  /*) ;;
  *) exit 2 ;;
  esac
done
case "$2" in
'' | 0* | *[!0-9]*) exit 2 ;;
esac
scripts=$(cd -P "$(dirname "$0")" && pwd -P)
trusted=$(cd -P "$scripts/../.." && pwd -P)
cd -P "$1"
if [ "$trusted" -ef . ]; then
  echo 'Используйте отдельную доверенную копию CLI.' >&2
  exit 1
fi

shift
exec sh "$scripts/python-cli.sh" agent-cli.py "$action" "$@"
