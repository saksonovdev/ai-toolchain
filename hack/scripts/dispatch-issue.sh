#!/bin/sh
# Точка входа таймера. Берём CLI из отдельной доверенной копии.
set -eu

if [ "$#" -ne 3 ]; then
  echo 'Укажите абсолютный путь к рабочей копии, ID и режим check-main, preview или run.' >&2
  exit 2
fi
for directory in "$0" "$1"; do
  case "$directory" in
  /*) ;;
  *) exit 2 ;;
  esac
done
case "$2" in
'' | 0* | *[!0-9]*) exit 2 ;;
esac
case "$3" in
check-main | preview | run) ;;
*) exit 2 ;;
esac

scripts=$(cd -P "$(dirname "$0")" && pwd -P)
trusted=$(cd -P "$scripts/../.." && pwd -P)
cd -P "$1"
if [ "$trusted" -ef . ]; then
  echo 'Не запускайте таймер из изменяемой рабочей копии.' >&2
  exit 1
fi

printf '{"mode":"%s","repo_id":%s}\n' "$3" "$2" |
  /bin/sh "$scripts/gh-cli.sh" dispatch
