#!/bin/sh

if [ "$#" -gt 0 ]; then
  printf 'Hello, %s\n' "$1"
else
  printf 'Hello, reader\n'
fi
