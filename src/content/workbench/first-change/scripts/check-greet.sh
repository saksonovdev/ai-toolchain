#!/bin/sh

set -eu

if [ "$#" -ne 1 ]; then
  printf 'Использование: sh check-greet.sh /путь/к/greet.sh\n' >&2
  exit 2
fi

script=$1

check() {
  label=$1
  expected=$2
  shift 2

  if ! actual=$(sh "$script" "$@"); then
    printf 'Ошибка запуска: %s\n' "$label" >&2
    return 1
  fi

  if [ "$actual" != "$expected" ]; then
    printf 'Ошибка: %s\n  Ожидалось: %s\n  Получено: %s\n' \
      "$label" "$expected" "$actual" >&2
    return 1
  fi

  printf 'OK: %s\n' "$label"
}

check 'без аргументов' 'Привет, мир!'
check 'имя с пробелом' 'Привет, Тестовый Лис!' 'Тестовый Лис'
