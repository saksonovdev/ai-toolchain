#!/bin/sh

# Record the patch generator's exit status independently of Gitleaks.
real_git=${GITLEAKS_REAL_GIT:?}
status_file=${GITLEAKS_GIT_STATUS:?}

if [ "$#" -ge 3 ] && [ "$1" = -C ]; then
  case "$3" in
  diff | log)
    directory=$2
    action=$3
    shift 3
    status=0
    "$real_git" -C "$directory" "$action" --no-ext-diff --no-textconv "$@" || status=$?
    printf '%s\n' "$status" >>"$status_file" || exit 1
    exit "$status"
    ;;
  esac
fi

exec "$real_git" "$@"
