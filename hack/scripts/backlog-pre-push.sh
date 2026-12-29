#!/bin/sh
set -eu

# Git сообщает вершину из ответа сервера в рамках самой отправки.
read -r local_ref local_sha remote_ref remote_sha
test "$local_ref" = "$BACKLOG_HEAD"
test "$local_sha" = "$BACKLOG_HEAD"
test "$remote_ref" = refs/heads/backlog
test "$remote_sha" = "$BACKLOG_REMOTE"
if read -r extra; then
  echo "Лишняя ссылка в отправке: ${extra%% *}. Проверьте конфигурацию Git." >&2
  exit 1
fi
