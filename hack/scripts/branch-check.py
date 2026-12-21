"""Автономная проверка для встраивания в таймер. Только стандартная библиотека."""

from email.utils import parsedate_to_datetime
import errno
import fcntl
import http.client
import json
import os
import re
import socket
import stat
import sys
import time
import urllib.error
import urllib.request


def deadline(exc):
    if isinstance(exc, urllib.error.HTTPError):
        headers = exc.headers or {}
        exhausted = headers.get("X-RateLimit-Remaining") == "0"
        retry = headers.get("Retry-After", "")
        until = None
        if re.fullmatch("[0-9]{1,10}", retry):
            until = int(time.time()) + int(retry)
        elif retry:
            try:
                date = parsedate_to_datetime(retry)
                if date.tzinfo:
                    until = int(date.timestamp())
            except (TypeError, ValueError, OverflowError, OSError):
                pass
        if exc.code == 403 and not exhausted and until is None:
            return None
        if exc.code in (403, 429) or 500 <= exc.code < 600:
            reset = headers.get("X-RateLimit-Reset", "")
            return max(until or 0, int(reset) if exhausted and re.fullmatch("[0-9]{1,10}", reset) else 0)
        return None
    cause = getattr(exc, "reason", exc)
    if (isinstance(cause, (ConnectionError, TimeoutError, http.client.IncompleteRead))
            or isinstance(cause, OSError) and cause.errno in (errno.ENETUNREACH, errno.EHOSTUNREACH)
            or isinstance(cause, socket.gaierror) and cause.errno == socket.EAI_AGAIN):
        return 0
    return None


def probe():
    url = "https://api.github.com/repos/saksonovdev/ai-toolchain/branches/main"
    with urllib.request.urlopen(url, timeout=20) as response:
        if response.url != url:
            sys.exit("GitHub перенаправил запрос")
        branch = json.load(response)
    if (branch["name"] != "main" or branch["protected"] is not True
            or branch["commit"]["sha"] != sys.argv[1]):
        sys.exit("Проверьте SHA и защиту main на GitHub")


def check():
    directory = os.open(".git", os.O_DIRECTORY | os.O_NOFOLLOW)
    fd = os.open("availability-main.json", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
                 0o600, dir_fd=directory)
    info = os.fstat(fd)
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or info.st_nlink != 1 or info.st_mode & 0o077):
        sys.exit("Проверьте файл ожидания main")
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    with os.fdopen(fd, "r+") as stream:
        raw = stream.read(1024)
        state = json.loads(raw) if raw else [0, 0]
        if (type(state) is not list or len(state) != 2 or len(raw) == 1024
                or not all(type(v) is int and v >= 0 for v in state)):
            sys.exit("Сверьте состояние ожидания main")
        errors, until = state
        if time.time() < until:
            sys.exit("Ожидание GitHub до " + str(until))
        try:
            probe()
        except (OSError, http.client.HTTPException) as exc:
            limit = deadline(exc)
            if limit is None:
                sys.exit("Сверьте права и доступность GitHub")
            until = max(limit, int(time.time()) + (900, 1800, 3600)[min(errors, 2)])
            errors += 1
        else:
            if not errors:
                return
            errors, until = 0, 0
        stream.seek(0)
        json.dump([errors, until], stream)
        stream.truncate()
        stream.flush()
        os.fsync(fd)
        if errors == 3:
            print("main: GitHub недоступен после трёх ошибок.", file=sys.stderr)
        if errors:
            sys.exit("Ожидание GitHub до " + str(until))
        print("main: доступ восстановлен.", file=sys.stderr)


check()
