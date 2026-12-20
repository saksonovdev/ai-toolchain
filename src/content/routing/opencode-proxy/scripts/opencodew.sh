#!/bin/sh
set -eu

# Configure the CLI process without changing the background service.

http=${OPENCODE_HTTP_PROXY:-${OPENCODE_HTTPS_PROXY:-}}
https=${OPENCODE_HTTPS_PROXY:-$http}

if [ -n "$http" ]; then
  export HTTP_PROXY="$http" http_proxy="$http"
  export HTTPS_PROXY="$https" https_proxy="$https"
fi

bypass=${OPENCODE_NO_PROXY-${NO_PROXY-${no_proxy-}}}
case "$bypass" in
'*') ;;
*) bypass="localhost,127.0.0.1,::1${bypass:+,$bypass}" ;;
esac
export NO_PROXY="$bypass" no_proxy="$bypass"

exec "${OPENCODE_BIN:-/opt/homebrew/bin/opencode}" "$@"
