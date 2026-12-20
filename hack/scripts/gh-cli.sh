#!/bin/sh
set -eu
exec sh "$(dirname "$0")/python-cli.sh" gh-cli.py "$@"
