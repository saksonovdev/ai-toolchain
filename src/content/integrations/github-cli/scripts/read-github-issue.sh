#!/usr/bin/env bash

set +x
set +a
unset token
set -eu

if [[ $# != 3 || ! $1 =~ ^[A-Za-z0-9-]+$ || ! $2 =~ ^[A-Za-z0-9_.-]+$ ||
  $2 == . || $2 == .. || ! $3 =~ ^[1-9][0-9]{0,8}$ ]]; then
  printf 'Укажите OWNER REPO NUMBER.\n' >&2
  exit 2
fi

scope="$1/$2"
number=$3
if [[ ! -t 0 ]]; then
  printf 'Запустите команду в своём терминале.\n' >&2
  exit 2
fi

token=''
IFS= read -r -s -p 'Fine-grained GitHub PAT: ' token
printf '\n' >&2
if [[ ! $token =~ ^github_pat_[A-Za-z0-9_]+$ ]]; then
  printf 'Ожидается fine-grained GitHub PAT.\n' >&2
  exit 2
fi

scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
unset GH_DEBUG DEBUG GITHUB_TOKEN GH_ENTERPRISE_TOKEN GITHUB_ENTERPRISE_TOKEN
if ! GH_TOKEN="$token" GH_CONFIG_DIR="$scratch" GH_PROMPT_DISABLED=1 GH_NO_UPDATE_NOTIFIER=1 \
  gh api --hostname github.com --method GET \
  -H 'Accept: application/vnd.github+json' \
  -H 'X-GitHub-Api-Version: 2026-03-10' \
  "repos/$scope/issues/$number" >"$scratch/issue.json" 2>/dev/null; then
  printf 'Не удалось прочитать задачу GitHub.\n' >&2
  exit 1
fi
unset token

jq -e --arg url "https://github.com/$scope/issues/$number" --argjson number "$number" '
  select(.number == $number and (has("pull_request") | not)
    and (.state == "open" or .state == "closed")
    and ((.html_url | ascii_downcase) == ($url | ascii_downcase)))
  | {number, state, html_url}
' "$scratch/issue.json"
