#!/bin/sh
set -eu

fail() {
  printf '%s\n' "$*" >&2
  exit 1
}

if [ "${DOCKER_HOST+x}${DOCKER_CONTEXT+x}${BUILDX_BUILDER+x}${BUILDKIT_HOST+x}" ]; then
  fail 'Запустите проверку без DOCKER_HOST, DOCKER_CONTEXT, BUILDX_BUILDER и BUILDKIT_HOST.'
fi

command -v docker >/dev/null 2>&1 || fail 'Проверка заблокирована: клиент Docker не найден.'

endpoint=$(docker context inspect --format '{{.Endpoints.docker.Host}}') ||
  fail 'Проверка заблокирована: не удалось определить подключение Docker.'

case "$endpoint" in
unix:///*) socket=${endpoint#unix://} ;;
*) fail 'Проверка заблокирована: контекст Docker должен указывать на локальный Unix-сокет.' ;;
esac

[ -S "$socket" ] || fail 'Проверка заблокирована: локальный сокет Docker недоступен.'
server=$(docker --host "$endpoint" version --format '{{.Server.Version}}') ||
  fail 'Проверка заблокирована: локальный движок Docker не отвечает.'
[ -n "$server" ] || fail 'Проверка заблокирована: не получена версия локального движка Docker.'

scratch=$(mktemp -d "${TMPDIR:-/tmp}/ai-toolchain-docker.XXXXXXXX")
iidfile=$scratch/image-id
trap 'rm -f -- "$iidfile"; rmdir -- "$scratch"' 0
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

DOCKER_BUILDKIT=1 docker --host "$endpoint" build --builder default --load --iidfile "$iidfile" .

image_id=$(cat "$iidfile") || fail 'Сборка не записала идентификатор образа.'
case "$image_id" in
sha256:*) digest=${image_id#sha256:} ;;
*) fail 'Сборка вернула недействительный идентификатор образа.' ;;
esac
case "$digest" in
*[!0123456789abcdef]*) fail 'Сборка вернула недействительный идентификатор образа.' ;;
esac
[ "${#digest}" -eq 64 ] || fail 'Сборка вернула недействительный идентификатор образа.'

actual=$(docker --host "$endpoint" run --rm --network=none --pull=never "$image_id")
if [ "$actual" != 'hello from Docker' ]; then
  printf 'Ожидался вывод «hello from Docker», получено: <%s>\n' "$actual" >&2
  exit 1
fi
printf '%s\n' "$actual"
