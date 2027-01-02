#!/bin/sh
set -eu
exec sh "$(dirname "$0")/python-cli.sh" decision-cli.py "$@"
