#!/bin/sh
set -eu

dir=$(dirname "$0")
venv=$dir/.venv
case "${1-}" in
gh-cli.py | tg-cli.py | agent-cli.py | spec-agent-cli.py | decision-cli.py | workspace.py) script=$dir/$1 ;;
*) exit 2 ;;
esac
shift

if [ ! -e "$venv" ] && [ ! -L "$venv" ]; then
  (umask 077 && mkdir "$venv" && python3 -I -B -m venv --without-pip "$venv")
fi
if [ -L "$venv" ] || [ ! -f "$venv/pyvenv.cfg" ] || [ ! -x "$venv/bin/python3" ]; then
  echo 'Проверьте hack/scripts/.venv: окружение Python недоступно.' >&2
  exit 1
fi
exec "$venv/bin/python3" -I -B "$script" "$@"
