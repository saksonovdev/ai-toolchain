#!/bin/sh
set -eu
exec sh "$(dirname "$0")/python-cli.sh" spec-agent-cli.py "$@"
