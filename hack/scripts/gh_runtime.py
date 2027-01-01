"""Привязка GitHub Apps и выбор роли для одной команды."""

import base64
import contextlib
import ctypes
from email.utils import parsedate_to_datetime
import errno
import hmac
import http.client
import json
import math
import os
from pathlib import Path
import re
import resource
import select
import signal
import socket
import ssl
import stat
import subprocess
import sys
import termios
import time


sys.path.insert(0, str(Path(__file__).resolve().parent))
from local_config import Failure, Store, git
from http_transport import connection
from gh_api import API, Forbidden, PrivacyViolation, RateLimited, Rejected, TemporaryFailure
import gh_approvers
import gh_audit
import gh_budget
import gh_budget_core


ACCOUNT = b"github-app-private-key"
ROLES = {
    "develop": {
        "metadata": "read", "contents": "write", "pull_requests": "write", "issues": "write",
    },
    "code-review": {"metadata": "read", "contents": "read", "pull_requests": "write"},
}
SETUP_MODE_ENV = "GH_APPS_NONINTERACTIVE"
CONFIRM = ("GH_APPS_CONFIRM_ID", "GH_APPS_CONFIRM_VISIBILITY")
MERGE_READ = {"checks": "read", "statuses": "read", "administration": "read"}
REVIEW_WRITE = {"checks": "write"}
WORKFLOWS_WRITE = {"workflows": "write"}
ACTIONS_READ = {"actions": "read"}
RELEASE_READ = {"checks": "read", "administration": "read"}
TICK_READ = {"checks": "read", **ACTIONS_READ}
ROLE_EXTRA = {"develop": {**MERGE_READ, **WORKFLOWS_WRITE, **ACTIONS_READ},
              "code-review": {**REVIEW_WRITE}}
RELEASE = ("release-check", "release-prepare", "release-publish")
WORKFLOW = (*RELEASE, "approvers", "queue", "backlog-issues", "issue", "preview-issue", "create-issue", "pause", "resume",
            "manage-issue", "assign", "commit", "push", "pr", "request-review", "review", "issue-resolve-thread", "merge")
REPO_ENV = "GH_APPS_REPOSITORY"
WORKSTATION_ENV = "GH_APPS_WORKSTATION"
ROLE_ENV = {
    "develop": ("GH_APPS_DEVELOP_APP_ID", "GH_APPS_DEVELOP_PEM_PATH"),
    "code-review": ("GH_APPS_CODE_REVIEW_APP_ID", "GH_APPS_CODE_REVIEW_PEM_PATH"),
}
SETUP_ENV = (REPO_ENV, WORKSTATION_ENV, *(name for pair in ROLE_ENV.values() for name in pair))
OWNER = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})")
REPO = re.compile(r"[A-Za-z0-9_.-]{1,100}")
REPO_INPUT = re.compile(
    rf"(?P<https>(?i:https://github\.com/))?"
    rf"(?P<owner>{OWNER.pattern})/(?P<repository>{REPO.pattern})/?"
)
WORKSTATION = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,62}")
SLUG = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,99}")
PEM = re.compile(
    rb"-----BEGIN ((?:RSA )?PRIVATE KEY)-----\r?\n"
    rb"(?:[A-Za-z0-9+/=]+\r?\n)+-----END \1-----\r?\n?"
)
PEM_LIMIT = 32 * 1024
SAFE_ENV = {"PATH": "/usr/bin:/bin", "LC_ALL": "C"}
FILE_FLAGS = os.O_NOFOLLOW | os.O_NONBLOCK


class Terminated(BaseException):
    pass


def positive_id(value):
    return type(value) is int and 0 < value < 2**63


def matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def valid_app_id(value):
    return isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{0,18}", value) and positive_id(int(value))


def configuration(owner, repository, workstation, ids):
    if not matches(OWNER, owner):
        raise Failure("Недопустимое имя владельца GitHub. Укажите логин без @.")
    if not matches(REPO, repository) or repository in {".", ".."}:
        raise Failure("Недопустимое имя репозитория GitHub. Укажите только имя, без владельца и URL.")
    if not matches(WORKSTATION, workstation):
        raise Failure(
            "Метка рабочего места: до 63 латинских букв, цифр, точек, дефисов или подчёркиваний."
        )
    if set(ids) != ROLES.keys() or not all(valid_app_id(i) for i in ids.values()):
        raise Failure("Укажите положительный App ID для каждой из двух ролей.")
    if len(set(ids.values())) != len(ROLES):
        raise Failure("Для ролей нужны разные App ID.")
    owner, repository, workstation = owner.lower(), repository.lower(), workstation.lower()
    return {
        "schema_version": 2,
        "repository": {"owner": owner, "name": repository},
        "workstation": workstation,
        "apps": {
            role: {
                "app_id": ids[role],
                "credentials": {
                    "provider": "macos_keychain",
                    "macos_keychain": {
                        "service": f"gh/{owner}/{repository}/{role}/{workstation}/key-01",
                        "account": ACCOUNT.decode("ascii"),
                    },
                },
            }
            for role in ROLES
        },
    }


def preserve_extensions(cfg, old):
    if "context" in old:
        if not isinstance(old["context"], dict):
            raise ValueError
        cfg["context"] = old["context"]
    for role in ROLES:
        credentials = cfg["apps"][role]["credentials"]
        for name, block in old["apps"][role]["credentials"].items():
            if name not in credentials:
                if not isinstance(block, dict):
                    raise ValueError
                credentials[name] = block


def snapshot(store):
    cfg, previous = store.snapshot()
    if cfg is None:
        return None, previous
    try:
        repository = cfg["repository"]
        expected = configuration(
            repository["owner"], repository["name"], cfg["workstation"],
            {role: cfg["apps"][role]["app_id"] for role in ROLES},
        )
        preserve_extensions(expected, cfg)
        if "approvers" in cfg:
            record = binding(cfg)
            if not record:
                raise ValueError
            gh_approvers.validate(cfg["approvers"], record["owner_id"], record["bots"])
            expected["approvers"] = cfg["approvers"]
        if type(cfg["schema_version"]) is int and cfg == expected:
            return cfg, previous
    except (ValueError, KeyError, TypeError, AttributeError, Failure):
        pass
    raise Failure("Проверьте формат манифеста GitHub и ссылки на Keychain. Файл не изменён.")


def unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def finite(value):
    number = float(value)
    if not math.isfinite(number):
        raise ValueError
    return number


def strict_json(raw):
    result = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_fields,
                        parse_constant=finite, parse_float=finite)
    # json.loads принимает одиночные суррогаты в escape-последовательностях.
    json.dumps(result, ensure_ascii=False).encode("utf-8")
    return result


def identity(info):
    return (info.st_dev, info.st_ino) if info is not None else None


def read_tty_line(tty):
    raw = tty.readline(4097)
    if not raw.endswith(b"\n") or len(raw) > 4096:
        raise Failure("Ввод прерван или строка слишком длинная.")
    return raw


def tty_line(tty, prompt, *, join_wrapped=False):
    fd = tty.fileno()
    os.write(fd, prompt.encode("utf-8"))
    start, end = b"\x1b[200~", b"\x1b[201~"
    raw = read_tty_line(tty)
    if not raw.startswith(start):
        if start in raw or end in raw:
            raise Failure("Вставляйте значение целиком в пустое поле.")
        if select.select([fd], [], [], 0)[0]:
            raise Failure("Обнаружены дополнительные строки ввода. Вводите ответы по одному.")
        return os.fsdecode(raw[:-1])
    block = bytearray(raw[len(start):])
    while end not in block and len(block) < 4096:
        block.extend(read_tty_line(tty))
    content, marker, after = bytes(block).partition(end)
    if len(block) > 4096 or not marker or after != b"\n" or start in content:
        raise Failure("Вставьте одно значение в пустое поле и нажмите Enter.")
    if not join_wrapped:
        if b"\n" in content or b"\r" in content:
            raise Failure("Для этого поля нужна одна строка. Запустите настройку снова.")
        return os.fsdecode(content)
    fragments = [line.strip(" \t\r") for line in os.fsdecode(content).strip().split("\n")]
    if not all(fragments):
        raise Failure("Вставьте URL одного репозитория без пустых строк внутри.")
    return "".join(fragments)


def require_outside_checkout(parent_fd):
    # Сравнение inode учитывает относительные пути, ссылки в родительских
    # компонентах и нечувствительность файловой системы к регистру.
    checkout = identity(os.stat("."))
    directory = os.dup(parent_fd)
    try:
        while True:
            current = identity(os.fstat(directory))
            if current == checkout:
                raise Failure("Укажите PEM вне рабочей копии Git.")
            ancestor = os.open("..", os.O_RDONLY | os.O_DIRECTORY, dir_fd=directory)
            os.close(directory)
            directory = ancestor
            if identity(os.fstat(directory)) == current:
                return
    finally:
        os.close(directory)


def read_pem(path):
    try:
        parent, name = os.path.split(os.path.expanduser(path))
        parent_fd = os.open(parent or ".", os.O_RDONLY | os.O_DIRECTORY)
        try:
            require_outside_checkout(parent_fd)
            fd = os.open(name, os.O_RDONLY | FILE_FLAGS, dir_fd=parent_fd)
        finally:
            os.close(parent_fd)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_nlink != 1:
                raise Failure("PEM должен быть обычным файлом текущего пользователя без жёстких ссылок.")
            pem = stream.read(PEM_LIMIT + 1)
    except (OSError, ValueError):
        raise Failure("Не удалось открыть PEM. Символические ссылки запрещены.") from None
    if len(pem) > PEM_LIMIT or not PEM.fullmatch(pem):
        raise Failure("Нужен незашифрованный файл приватного ключа PEM.")
    return pem


def terminate(_signum, _frame):
    raise Terminated


@contextlib.contextmanager
def handle_sigterm():
    previous = signal.signal(signal.SIGTERM, terminate)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, previous)


@contextlib.contextmanager
def operator_tty():
    try:
        fd = os.open("/dev/tty", os.O_RDWR | os.O_NOCTTY)
    except OSError:
        raise Failure("Запустите настройку в своём терминале.") from None
    # Не вычитываем следующий ответ в буфер Python до проверки очереди TTY.
    with os.fdopen(fd, "rb", buffering=0) as tty:
        if not os.isatty(tty.fileno()):
            raise Failure("Запустите настройку в своём терминале.")
        try:
            os.write(fd, b"\x1b[?2004h")
            yield tty
        except BaseException:
            # Не передаём остаток отклонённой вставки обратно в shell.
            with contextlib.suppress(OSError, termios.error):
                termios.tcflush(fd, termios.TCIFLUSH)
            raise
        finally:
            with contextlib.suppress(OSError):
                os.write(fd, b"\x1b[?2004l")


def repository_input(text):
    match = REPO_INPUT.fullmatch(text.strip())
    if match is None:
        raise Failure("Укажите URL репозитория на https://github.com или владелец/репозиторий.")
    repository = match["repository"]
    if match["https"] and repository.endswith(".git"):
        repository = repository.removesuffix(".git")
    if not repository or repository in {".", ".."}:
        raise Failure("Укажите имя репозитория GitHub.")
    return match["owner"], repository


def app_id_input(role, text):
    value = text.strip()
    if not valid_app_id(value):
        raise Failure(f"{role}: укажите положительный App ID.")
    return value


def setup_key(role, path):
    try:
        return read_pem(path)
    except Failure as exc:
        raise Failure(f"{role}: {exc}") from None


def check_parameters(environ):
    if any(name.startswith("GH_APPS_") and name not in (SETUP_MODE_ENV, *SETUP_ENV, *CONFIRM) for name in environ):
        raise Failure("Неизвестный параметр GH_APPS_*. Проверьте имена переменных.")
    if any(name in environ for name in CONFIRM):
        if not valid_app_id(environ.get(CONFIRM[0])) or environ.get(CONFIRM[1]) not in ("public", "private"):
            raise Failure("Укажите вместе GH_APPS_CONFIRM_ID и GH_APPS_CONFIRM_VISIBILITY (public или private).")


def setup_from_env(environ):
    check_parameters(environ)
    mode = environ.get(SETUP_MODE_ENV)
    if mode is None and not any(name in environ for name in SETUP_ENV):
        return None
    if mode != "1":
        raise Failure(f"Для настройки через окружение укажите {SETUP_MODE_ENV}=1.")
    missing = [name for name in SETUP_ENV if not environ.get(name)]
    if missing:
        raise Failure("Укажите переменные: " + ", ".join(missing) + ".")
    owner, repository = repository_input(environ[REPO_ENV])
    ids = {role: app_id_input(role, environ[id_var]) for role, (id_var, _) in ROLE_ENV.items()}
    cfg = configuration(owner, repository, environ[WORKSTATION_ENV].strip(), ids)
    paths = {}
    for role, (_, path_var) in ROLE_ENV.items():
        path = environ[path_var]
        if not path.strip() or "\n" in path or "\r" in path or path.lstrip().startswith("-----BEGIN "):
            raise Failure(f"{path_var}: укажите путь к PEM-файлу, а не содержимое ключа.")
        paths[role] = path
    return cfg, paths


def setup_input(tty):
    owner, repository = repository_input(tty_line(
        tty, "Репозиторий GitHub (ссылка HTTPS или владелец/репозиторий): ", join_wrapped=True,
    ))
    confirmation = tty_line(
        tty, f"Выбран репозиторий GitHub: {owner.lower()}/{repository.lower()}. Подтвердите (да): ",
    )
    if confirmation.strip().casefold() != "да":
        raise Failure("Репозиторий не подтверждён. Запустите настройку снова.")
    workstation = tty_line(tty, "Метка рабочего места: ").strip()
    ids = {
        role: app_id_input(role, tty_line(tty, f"Укажите App ID для роли агента {role}: "))
        for role in ROLES
    }
    cfg = configuration(owner, repository, workstation, ids)
    keys = {}
    for role in ROLES:
        keys[role] = setup_key(role, tty_line(tty, f"Укажите путь к PEM-файлу для роли агента {role}: "))
    return cfg, keys


def bind(lib, name, args, result=ctypes.c_int32):
    function = getattr(lib, name)
    function.argtypes = args
    function.restype = result
    return function


class Keychain:
    NOT_FOUND = -25300
    DUPLICATE = -25299

    def __init__(self):
        p, u, s = ctypes.c_void_p, ctypes.c_uint32, ctypes.c_char_p
        pp, up = ctypes.POINTER(p), ctypes.POINTER(u)
        security = ctypes.CDLL("/System/Library/Frameworks/Security.framework/Security")
        core = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        self.release = bind(core, "CFRelease", [p], None)
        self.copy_default = bind(security, "SecKeychainCopyDefault", [pp])
        self.interaction = bind(security, "SecKeychainSetUserInteractionAllowed", [ctypes.c_ubyte])
        self.read = bind(security, "SecKeychainFindGenericPassword", [p, u, s, u, s, up, pp, pp])
        self.free = bind(security, "SecKeychainItemFreeContent", [p, p])
        self.add = bind(security, "SecKeychainAddGenericPassword", [p, u, s, u, s, u, s, pp])
        self.default = p()

    def __enter__(self):
        if self.interaction(False) != 0 or self.copy_default(ctypes.byref(self.default)) != 0:
            raise Failure("Не удалось открыть связку Keychain по умолчанию.")
        return self

    def __exit__(self, *_):
        if self.default:
            self.release(self.default)

    def query(self, label):
        service = label.encode("ascii")
        length, data = ctypes.c_uint32(), ctypes.c_void_p()
        result = self.read(
            self.default, len(service), service, len(ACCOUNT), ACCOUNT,
            ctypes.byref(length), ctypes.byref(data), None,
        )
        if result == self.NOT_FOUND:
            return None
        if result != 0:
            raise Failure("Не удалось прочитать запись Keychain. Проверьте доступ к связке.")
        try:
            if not data or not 0 < length.value <= PEM_LIMIT:
                raise Failure("Запись Keychain не содержит ожидаемый PEM.")
            return ctypes.string_at(data, length.value)
        finally:
            if data:
                self.free(None, data)

    def create(self, label, pem):
        service = label.encode("ascii")
        result = self.add(
            self.default, len(service), service, len(ACCOUNT), ACCOUNT, len(pem), pem,
            None,
        )
        if result == self.DUPLICATE:
            return False
        if result != 0:
            raise Failure("Не удалось добавить запись Keychain.")
        return True


def jwt_part(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=")


def sign(pem, message):
    if len(pem) > PEM_LIMIT or not PEM.fullmatch(pem):
        raise Failure("В Keychain нет незашифрованного ключа PEM ожидаемого формата.")
    read_end, write_end = os.pipe()
    try:
        # В коротком сообщении нет секрета. PEM читается только из stdin дочернего процесса.
        try:
            os.write(write_end, message)
        finally:
            os.close(write_end)
        result = subprocess.run(
            ["/usr/bin/openssl", "dgst", "-sha256", "-sign", "/dev/stdin",
             "-passin", "pass:", "-sigopt", "rsa_padding_mode:pkcs1", f"/dev/fd/{read_end}"],
            input=pem, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, pass_fds=(read_end,),
            env={**SAFE_ENV, "OPENSSL_CONF": "/dev/null"}, timeout=10, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        raise Failure("Не удалось подписать JWT через системный OpenSSL.") from None
    finally:
        os.close(read_end)
    if result.returncode or not result.stdout:
        raise Failure("OpenSSL не смог подписать JWT. Нужен незашифрованный ключ RSA.")
    return result.stdout


def app_jwt(app_id, pem):
    now = int(time.time())
    message = jwt_part(b'{"alg":"RS256","typ":"JWT"}') + b"." + jwt_part(
        json.dumps({"iss": str(app_id), "iat": now - 60, "exp": now + 540}).encode("ascii")
    )
    return (message + b"." + jwt_part(sign(pem, message))).decode("ascii")


def retry_after(value):
    if isinstance(value, str):
        if re.fullmatch(r"[0-9]{1,10}", value):
            return int(time.time()) + int(value)
        try:
            date = parsedate_to_datetime(value)
            if date.tzinfo:
                return max(0, int(date.timestamp()))
        except (ValueError, TypeError, OverflowError, OSError):
            pass
    return None


def retry_deadline(response):
    deadline = retry_after(response.getheader("Retry-After")) or 0
    reset = response.getheader("X-RateLimit-Reset")
    if (response.getheader("X-RateLimit-Remaining") == "0"
            and isinstance(reset, str) and re.fullmatch(r"[0-9]{1,10}", reset)):
        deadline = max(deadline, int(reset))
    return deadline


def rate_limit_hint(response, deadline=0):
    if response.status not in (403, 429):
        return ""
    retry = response.getheader("Retry-After")
    exhausted = response.getheader("X-RateLimit-Remaining") == "0"
    has_delay = isinstance(retry, str) and re.fullmatch(r"[0-9]{1,10}", retry)
    if response.status == 403 and not exhausted and retry_after(retry) is None:
        return ""
    hint = " Достигнут лимит запросов GitHub."
    if has_delay:
        hint += f" Подождите {int(retry)} с."
    if deadline:
        try:
            stamp = gh_audit.utc(deadline)
        except (OverflowError, OSError, ValueError):
            return hint
        return f"{hint} Сброс: {stamp}."
    return hint


def with_role(exc, role):
    message = f"{role}: {exc}"
    if isinstance(exc, TemporaryFailure):
        error = type(exc)(message, exc.until)
    else:
        error = type(exc)(message)
    error.role = role
    status = getattr(exc, "status", None)
    if status is not None:
        error.status = status
    return error


def temporary_network_error(exc):
    return (isinstance(exc, (TimeoutError, ConnectionError, http.client.IncompleteRead))
            or isinstance(exc, socket.gaierror) and exc.errno == socket.EAI_AGAIN
            or isinstance(exc, OSError) and exc.errno in (errno.ENETUNREACH, errno.EHOSTUNREACH))


class GitHub:
    def __init__(self):
        # Не используем SSLKEYLOGFILE и пути к CA из переменных окружения.
        self.tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        paths = ssl.get_default_verify_paths()
        cafile, capath = paths.openssl_cafile, paths.openssl_capath
        cafile = cafile if cafile and os.path.isfile(cafile) else None
        capath = capath if capath and os.path.isdir(capath) else None
        if not cafile and not capath:
            raise Failure("Не найдено штатное хранилище корневых сертификатов Python.")
        self.tls.load_verify_locations(cafile=cafile, capath=capath)
        self.budget = gh_budget.Budget()

    def budget_scope(self, base, path):
        return gh_budget.scope_for_path(base, path)

    def reserve_budget(self, scope, *, role=None):
        budget = getattr(self, "budget", None)
        if budget is None:
            return None
        return budget.reserve(scope, role=role)

    def release_budget(self, reservation):
        budget = getattr(self, "budget", None)
        if budget is not None and reservation is not None:
            budget.release(reservation)

    def record_budget_restriction(self, scope, until, *, role=None):
        budget = getattr(self, "budget", None)
        if budget is None:
            return
        budget.record_restriction(scope, until, role=role, reason="rate-limited")

    def call(self, step, method, path, credential, expected=200, payload=None, *,
             page=False, scope=None, reservation=None, role=None):
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2026-03-10",
            "User-Agent": "ai-toolchain-github-apps",
        }
        if credential is not None:
            headers["Authorization"] = "Bearer " + credential
        body = None
        if payload is not None:
            body = json.dumps(payload, allow_nan=False).encode("ascii")
            headers["Content-Type"] = "application/json"
        if reservation is not None:
            reservation.role = reservation.role or role
        budget = getattr(self, "budget", None)
        if budget is not None:
            if scope is None:
                raise Failure("Не указана область бюджета запросов GitHub.")
            if reservation is None:
                reservation = self.reserve_budget(scope, role=role)
            reservation.sent = True
            reservation.scope = scope
            reservation.data["scope"] = scope
        recorded = False

        def complete(meta):
            nonlocal recorded
            if reservation is None or recorded:
                return
            recorded = True
            payload = dict(meta)
            if payload.get("role") is None:
                payload["role"] = role
            return budget.complete(reservation, payload)

        # http.client не перенаправляет запросы и не читает настройки gh.
        self.last_meta = None
        try:
            with connection("api.github.com", context=self.tls) as conn:
                conn.request(method, path, body=body, headers=headers)
                response = conn.getresponse()
                remaining = response.getheader("X-RateLimit-Remaining")
                reset = response.getheader("X-RateLimit-Reset")
                limit = response.getheader("X-RateLimit-Limit")
                retry = response.getheader("Retry-After")
                remaining_value = (int(remaining) if isinstance(remaining, str)
                                   and re.fullmatch(r"[0-9]{1,10}", remaining) else None)
                reset_value = (int(reset) if isinstance(reset, str)
                               and re.fullmatch(r"[0-9]{1,10}", reset) else None)
                limit_value = (int(limit) if isinstance(limit, str)
                               and re.fullmatch(r"[0-9]{1,10}", limit) else None)
                self.last_meta = {
                    "status": response.status,
                    "remaining": remaining_value,
                    "reset": reset_value,
                    "limit": limit_value,
                }
                meta = {"status": response.status, "remaining": remaining_value,
                        "reset": reset_value, "limit": limit_value,
                        "retry_after": retry if isinstance(retry, str) else None,
                        "until": 0}
                if response.status != expected:
                    message = f"{step}: неожиданный HTTP {response.status} от GitHub."
                    deadline = retry_deadline(response)
                    hint = rate_limit_hint(response, deadline)
                    if hint:
                        failure = RateLimited(message + hint, deadline)
                        failure.status = response.status
                        entry = complete({**meta, "kind": "rate_limited", "until": deadline})
                        if deadline <= 0 and isinstance(entry, dict) and entry.get("until"):
                            until = entry["until"]
                            failure = RateLimited(
                                f"{failure} Следующая проверка после {gh_budget_core.utc(until)}. "
                                f"Остаток: {entry.get('remaining') if entry.get('remaining') is not None else 'неизвестен'} "
                                f"(источник: {entry.get('source', 'none')}).",
                                until)
                            failure.status = response.status
                        raise failure
                    if 500 <= response.status < 600:
                        failure = TemporaryFailure(message, deadline)
                        failure.status = response.status
                        complete({**meta, "kind": "temporary", "until": deadline})
                        raise failure
                    if (method == "POST" and response.status == 403
                            and (path.endswith("/assignees") or path == "/graphql")):
                        reason = strict_json(response.read(4097))
                        if (isinstance(reason, dict) and reason.get("message") in
                                ("Forbidden", "Resource not accessible by integration")
                                and "errors" not in reason):
                            failure = Forbidden(message)
                            failure.status = response.status
                            complete({**meta, "kind": "denied"})
                            raise failure
                    error = Rejected if method == "POST" and response.status == 422 else Failure
                    failure = error(message)
                    failure.status = response.status
                    complete({**meta, "kind": "denied"})
                    raise failure
                complete({**meta, "kind": "success"})
                if expected == 404:
                    return None
                links = [value for key, value in response.getheaders() if key.lower() == "link"]
                if links and not page:
                    raise Failure("Неполный ответ GitHub. Проверьте разбиение на страницы.")
                if expected == 204:
                    return None
                # Compare включает патчи файлов даже при проверке одного коммита.
                comparison = method == "GET" and re.fullmatch(
                    r"/repos/[^/]+/[^/]+/compare/main\.\.\.[0-9a-f]{40}", path)
                limit = (16 if page or comparison else 1) * 1024 * 1024
                data = response.read(limit + 1)
                if isinstance(response.length, int) and response.length:
                    raise ValueError
            if len(data) > limit:
                raise ValueError
            result = strict_json(data)
            if page:
                return result, ",".join(links) if links else None
            if (method in ("POST", "DELETE") and "/labels" in path
                    and isinstance(result, list) and all(isinstance(x, dict) for x in result)):
                return result
            if not isinstance(result, dict):
                raise ValueError
            return result
        except Failure as exc:
            if reservation is not None and not recorded:
                complete({"kind": "temporary" if isinstance(exc, TemporaryFailure) else "denied",
                          "until": getattr(exc, "until", 0), "status": getattr(exc, "status", None)})
            if temporary_network_error(getattr(exc, "transport_error", None)):
                raise TemporaryFailure(str(exc)) from None
            raise
        except (OSError, http.client.HTTPException, ValueError, RecursionError) as exc:
            if reservation is not None and not recorded:
                complete({"kind": "temporary", "until": 0, "status": None})
            if temporary_network_error(exc):
                raise TemporaryFailure(f"{step}: временная ошибка сети GitHub.") from None
            raise Failure(f"{step}: ошибка соединения или формата ответа GitHub.") from None


def full_name(cfg):
    return "{owner}/{name}".format(**cfg["repository"])


def origin(repo):
    allowed = {prefix + repo + suffix for prefix in (
        "https://github.com/", "git@github.com:", "ssh://git@github.com/",
    ) for suffix in ("", ".git")}
    raw = git("config", "-z", "--get-all", "remote.origin.url")
    value = raw.stdout.removesuffix(b"\0")
    if raw.returncode or not value.isascii() or value.decode().lower() not in allowed:
        raise Failure("Проверьте единственный URL origin: нужен указанный репозиторий на github.com.")
    for flags in ((), ("--push",)):
        effective = git("remote", "get-url", *flags, "--all", "origin")
        if effective.returncode or effective.stdout != value + b"\n":
            raise Failure("Проверьте URL чтения и записи origin. Исключите перенаправление Git.")
    return value.decode("ascii")


def binding(cfg):
    context = cfg.get("context", {})
    if "workflow" not in context:
        return None
    record = context["workflow"]
    try:
        bots = record["bots"]
        if (record["repo"] == full_name(cfg) and positive_id(record["repo_id"])
                and positive_id(record["owner_id"]) and record["visibility"] in ("public", "private")
                and isinstance(record["origin"], str)
                and record["app_ids"] == {role: cfg["apps"][role]["app_id"] for role in ROLES}
                and bots.keys() == ROLES.keys()
                and all(positive_id(bot["id"]) and isinstance(bot["login"], str)
                        and bot["login"].endswith("[bot]") and matches(SLUG, bot["login"][:-5])
                        for bot in bots.values())
                and len({bot["id"] for bot in bots.values()}) == 2
                and len({bot["login"].lower() for bot in bots.values()}) == 2):
            return record
    except (TypeError, KeyError, AttributeError):
        pass
    raise Failure("Проверьте идентификаторы в привязке. Повторите gh:apps:connect с подтверждением.")


def check_origin(cfg):
    url = origin(full_name(cfg))
    record = binding(cfg)
    if record and record["origin"] != url:
        raise Failure("URL origin изменился. Повторите gh:apps:connect с подтверждением.")
    return url


def reject_public_app(app):
    if "public" in app and app["public"] is not False:
        raise PrivacyViolation("Приложение не подтверждено как приватное.")


def scoped_call(api, scope, role, step, method, path, credential, **kwargs):
    if getattr(api, "budget", None) is not None:
        kwargs.setdefault("scope", scope)
        kwargs.setdefault("role", role)
    return api.call(step, method, path, credential, **kwargs)


def verify_role(api, cfg, role, pem, *, target=None, merge=False, workflows=False, review=False,
                audit=False, facts=None, required=None):
    app_id = int(cfg["apps"][role]["app_id"])
    base = dict(ROLES[role])
    optional = dict(ROLE_EXTRA[role])
    jwt = app_jwt(app_id, pem)
    app_scope = gh_budget.app_scope(app_id)
    app = scoped_call(api, app_scope, role, "Приложение", "GET", "/app", jwt)
    slug = app.get("slug")
    if not positive_id(app.get("id")) or app["id"] != app_id:
        raise PrivacyViolation("GitHub вернул приложение с другим App ID.")
    granted = app.get("permissions")
    if not isinstance(granted, dict):
        raise Failure("Права приложения не совпадают с правами роли.")
    if not base.items() <= granted.items():
        missing = sorted(f"{key}: {value}" for key, value in base.items()
                         if granted.get(key) != value)
        raise Failure(
            f"{role}: для операции нужны права GitHub App: {', '.join(missing)}. "
            "Владелец выдаёт их отдельным решением; команда новых прав не предоставляет."
        )
    if not granted.items() <= {**base, **optional}.items():
        raise Failure("Права приложения не совпадают с правами роли.")
    needed = dict(base)
    if review:
        if role != "code-review" or not target:
            raise Failure("Для публикации ревью проверьте привязку и право Checks: write у code-review.")
        needed.update(REVIEW_WRITE)
    if merge:
        if role != "develop":
            raise Failure("Для merge проверьте права develop: checks, statuses и administration на чтение.")
        needed.update(MERGE_READ)
    if workflows:
        if role != "develop" or not target:
            raise Failure("Для изменения GitHub Actions нужно право Workflows: write у develop.")
        needed.update(WORKFLOWS_WRITE)
    if required is not None:
        if (not isinstance(required, dict) or not required
                or not all(isinstance(k, str) and isinstance(v, str) for k, v in required.items())
                or not set(required) <= set(optional)):
            raise Failure("Проверьте права операции GitHub.")
        needed.update(required)
    if not needed.items() <= granted.items():
        missing = sorted(f"{key}: {value}" for key, value in needed.items()
                         if granted.get(key) != value)
        raise Failure(
            f"{role}: для операции нужны права GitHub App: {', '.join(missing)}. "
            "Владелец выдаёт их отдельным решением; команда новых прав не предоставляет."
        )
    rights = needed
    if not matches(SLUG, slug):
        raise Failure("GitHub не подтвердил имя приложения.")
    reject_public_app(app)

    repository = cfg["repository"]
    repo = f"{repository['owner']}/{repository['name']}"
    installation = scoped_call(
        api, app_scope, role, f"Установка для {repo}", "GET",
        f"/repos/{repo}/installation", jwt)
    installation_id = installation.get("id")
    account = installation.get("account")
    login = account.get("login") if isinstance(account, dict) else None
    if (
        not positive_id(installation_id)
        or not positive_id(installation.get("app_id"))
        or installation["app_id"] != app_id
        or not isinstance(login, str) or login.lower() != repository["owner"]
        or installation.get("repository_selection") != "selected"
        or "suspended_at" not in installation or installation["suspended_at"] is not None
    ):
        raise PrivacyViolation("GitHub не подтвердил активную установку приложения для выбранных репозиториев.")
    if installation.get("permissions") != granted:
        raise Failure("Права установки не совпадают с правами роли.")

    # GET /app не обещает поле public. Публичный App доступен по slug без авторизации;
    # 404 принимаем только после успешной проверки того же slug с токеном установки.
    app_path = f"/apps/{slug}"
    if audit:
        try:
            scoped_call(api, gh_budget.ANONYMOUS, role, "Публичная доступность приложения",
                        "GET", app_path, None, expected=404)
        except TemporaryFailure:
            raise
        except Failure as exc:
            if getattr(exc, "status", None) == 200:
                raise PrivacyViolation("Приложение доступно по адресу без авторизации.") from None
            raise
        meta = getattr(api, "last_meta", None)
        if facts is not None and isinstance(meta, dict):
            facts["privacy_meta"] = {
                "remaining": meta.get("remaining") if type(meta.get("remaining")) is int else None,
                "reset": meta.get("reset") if type(meta.get("reset")) is int else None,
            }
    scope_request = {"repository_ids": [target["repo_id"]]} if target else {"repositories": [repository["name"]]}
    minted = scoped_call(
        api, app_scope, role, "Токен установки", "POST",
        f"/app/installations/{installation_id}/access_tokens", jwt,
        expected=201, payload={**scope_request, "permissions": rights},
    )
    if minted.get("permissions") != rights or minted.get("repository_selection", "selected") != "selected":
        raise Failure("GitHub выдал токен с неожиданными правами или областью доступа.")
    token = minted.get("token")
    if not isinstance(token, str) or not re.fullmatch(r"ghs_[A-Za-z0-9_.-]{1,8192}", token):
        raise Failure("GitHub не вернул токен установки ожидаемого формата.")
    install_scope = gh_budget.installation_scope(installation_id)
    private_app = scoped_call(api, install_scope, role, "Видимость приложения для установки",
                              "GET", app_path, token)
    reject_public_app(private_app)
    if not positive_id(private_app.get("id")) or private_app["id"] != app_id:
        raise PrivacyViolation("Не удалось подтвердить видимость приложения для установки.")
    scope = scoped_call(api, install_scope, role, "Область токена", "GET",
                        "/installation/repositories?per_page=2", token)
    repos = scope.get("repositories")
    count = scope.get("total_count")
    if type(count) is not int or count != 1 or not isinstance(repos, list) or len(repos) != 1:
        raise Failure("Токен установки должен открывать ровно один репозиторий.")
    entry = repos[0]
    visibility = target["visibility"] if target else "private"
    if (
        not isinstance(entry, dict)
        or not positive_id(entry.get("id"))
        or not isinstance(entry.get("full_name"), str)
        or entry["full_name"].lower() != repo
        or entry.get("private") is not (visibility == "private")
        or entry.get("visibility", None if target else "private") != visibility
    ):
        raise Failure("Проверьте имя и видимость репозитория для токена установки.")
    base_permissions = {key: granted[key] for key in ROLES[role]}
    if not target:
        if facts is not None:
            facts.update({
                "app_id": str(app_id), "slug": slug, "installation_id": installation_id,
                "repository_selection": installation.get("repository_selection"),
                "permissions": base_permissions, "repository_id": entry["id"],
                "owner_id": None, "bot": None,
            })
        return entry["id"], None, None, None

    owner = entry.get("owner")
    if (entry["id"] != target["repo_id"] or not isinstance(owner, dict)
            or owner.get("type") != "User" or account.get("type") != "User"
            or not positive_id(owner.get("id")) or not positive_id(account.get("id"))
            or owner["id"] != account["id"] or owner["id"] != target.get("owner_id", owner["id"])
            or not isinstance(owner.get("login"), str) or owner["login"].lower() != repository["owner"]):
        raise Failure("Проверьте ID репозитория и владельца. Нужна личная учётная запись.")
    bot = scoped_call(api, install_scope, role, "Бот приложения", "GET",
                      f"/users/{slug}%5Bbot%5D", token)
    if (bot.get("type") != "Bot" or not positive_id(bot.get("id"))
            or not isinstance(bot.get("login"), str) or bot["login"].lower() != slug.lower() + "[bot]"):
        raise Failure("Не удалось подтвердить бота. Проверьте GitHub App.")
    identity = {"id": bot["id"], "login": bot["login"]}
    if "bots" in target and target["bots"][role] != identity:
        raise PrivacyViolation("Бот изменился. Повторите gh:apps:connect с подтверждением.")
    if facts is not None:
        facts.update({
            "app_id": str(app_id), "slug": slug, "installation_id": installation_id,
            "repository_selection": installation.get("repository_selection"),
            "permissions": base_permissions, "repository_id": entry["id"],
            "owner_id": owner["id"], "bot": dict(identity),
        })
    return entry["id"], owner["id"], identity, token


def privacy_meta_deadline(meta, now):
    if (isinstance(meta, dict) and meta.get("remaining") == 0
            and type(meta.get("reset")) is int and meta["reset"] > now):
        return meta["reset"]
    return 0


def record_privacy_success(facts, role, now):
    deadline = privacy_meta_deadline(facts.get("privacy_meta") if isinstance(facts, dict) else None, now)
    if deadline > now:
        gh_audit.record_restriction(deadline, role=role, reason="remaining-zero", now=now)


def audit_success_deadline(facts, now):
    deadline = 0
    role_name = None
    for role in ROLES:
        current = privacy_meta_deadline(facts.get(role, {}).get("privacy_meta"), now)
        if current > deadline:
            deadline, role_name = current, role
    return deadline, role_name


def note_audit_success(facts, now):
    deadline, role = audit_success_deadline(facts, now)
    if deadline > now:
        gh_audit.record_restriction(deadline, role=role, reason="remaining-zero", now=now)
    else:
        gh_audit.clear_restriction(now=now)


def verify_both(api, cfg, keys, *, enrollment=None, audit=False, persist=True, now=None):
    now = int(time.time()) if now is None else int(now)
    repository_id = None
    target = enrollment or binding(cfg)
    bots = {}
    if not audit:
        confirmation = None
        if target is not None:
            confirmation = gh_audit.require_confirmation(cfg, target, now=now)
        all_facts = {}
        for role in ROLES:
            role_facts = {}
            try:
                verified_id, owner_id, bot, _ = verify_role(
                    api, cfg, role, keys[role], target=target, audit=False, facts=role_facts)
            except Failure as exc:
                if isinstance(exc, PrivacyViolation):
                    gh_audit.invalidate(now=now)
                raise with_role(exc, role) from None
            if enrollment:
                enrollment["owner_id"] = owner_id
                bots[role] = bot
            if confirmation is not None:
                gh_audit.require_role_facts(confirmation, role, role_facts)
            if repository_id is not None and repository_id != verified_id:
                raise Failure(f"{role}: GitHub вернул другой идентификатор репозитория.")
            repository_id = verified_id
            all_facts[role] = role_facts
        if enrollment:
            cfg["context"] = {**cfg.get("context", {}), "workflow": {**enrollment, "bots": bots}}
            binding(cfg)
            if persist:
                gh_audit.confirm(cfg, binding(cfg), all_facts, now=now)
            note_audit_success(all_facts, now)
        return all_facts

    gh_audit.check_rollback(now)
    gh_audit.require_unrestricted(now=now)
    all_facts = {}
    try:
        for role in ROLES:
            role_facts = {}
            try:
                verified_id, owner_id, bot, _ = verify_role(
                    api, cfg, role, keys[role], target=target, audit=True, facts=role_facts)
            except Failure as exc:
                record_privacy_success(role_facts, role, now)
                raise with_role(exc, role) from None
            record_privacy_success(role_facts, role, now)
            if enrollment:
                enrollment["owner_id"] = owner_id
                bots[role] = bot
            if repository_id is not None and repository_id != verified_id:
                raise Failure(f"{role}: GitHub вернул другой идентификатор репозитория.")
            repository_id = verified_id
            all_facts[role] = role_facts
    except PrivacyViolation:
        if target is not None:
            gh_audit.invalidate(now=now)
        raise
    except TemporaryFailure as exc:
        deadline = exc.until if exc.until > now else 0
        if isinstance(exc, RateLimited) and deadline <= now:
            deadline = now + 60
            exc.until = deadline
        if deadline > now:
            reason = "temporary" if type(exc) is TemporaryFailure else "rate-limited"
            gh_audit.record_restriction(deadline, role=exc.role, reason=reason, now=now)
        raise
    if enrollment:
        cfg["context"] = {**cfg.get("context", {}), "workflow": {**enrollment, "bots": bots}}
        binding(cfg)
        target = binding(cfg)
    note_audit_success(all_facts, now)
    if target is not None and persist:
        gh_audit.confirm(cfg, target, all_facts, now=now)
    return all_facts


def get_keys(keychain, cfg):
    found = {}
    for role, entry in cfg["apps"].items():
        try:
            found[role] = keychain.query(entry["credentials"]["macos_keychain"]["service"])
        except Failure as exc:
            raise Failure(f"{role}: {exc}") from None
    return found


def install_keys(keychain, cfg, keys, existing, pending):
    attempted_add = False
    try:
        for role, entry in cfg["apps"].items():
            if existing[role] is None:
                label = entry["credentials"]["macos_keychain"]["service"]
                attempted_add = True
                try:
                    added = keychain.create(label, keys[role])
                    if not added:
                        found = keychain.query(label)
                except Failure as exc:
                    raise Failure(f"{role}: {exc}") from None
                if not added:
                    compare_keys(keys, {role: found}, require_present=True)
        compare_keys(keys, get_keys(keychain, cfg), require_present=True)
        pending.install()
    except BaseException:
        # Другая рабочая копия могла уже привязать эти записи. Не удаляем их
        # даже при сбое до записи локального файла.
        if attempted_add:
            print(
                "Записи Keychain не удалены. Проверьте gh:apps:status; для повтора настройки "
                "используйте те же параметры и те же PEM.",
                file=sys.stderr,
            )
        raise


def compare_keys(expected, existing, require_present=False):
    for role, found in existing.items():
        if found is None:
            if require_present:
                raise Failure(f"{role}: запись Keychain не найдена.")
        elif not hmac.compare_digest(found, expected[role]):
            raise Failure(
                f"{role}: запись Keychain уже содержит другой PEM. Существующий ключ не заменён."
            )


def connect_apps():
    provided = setup_from_env(os.environ)
    store = Store("github")
    old, previous = snapshot(store)
    with handle_sigterm(), store.locked() as lock:
        if provided is None:
            with operator_tty() as tty:
                cfg, keys = setup_input(tty)
        else:
            cfg, paths = provided
            print(f"Выбран репозиторий GitHub: {cfg['repository']['owner']}/{cfg['repository']['name']}", file=sys.stderr)
            keys = {role: setup_key(role, path) for role, path in paths.items()}
        if old is not None:
            preserve_extensions(cfg, old)
        enrollment = None
        if CONFIRM[0] in os.environ:
            enrollment = {
                "repo": full_name(cfg), "origin": origin(full_name(cfg)),
                "repo_id": int(os.environ[CONFIRM[0]]), "visibility": os.environ[CONFIRM[1]],
                "app_ids": {role: cfg["apps"][role]["app_id"] for role in ROLES},
            }
        else:
            check_origin(cfg)
        with Keychain() as keychain:
            existing = get_keys(keychain, cfg)
            compare_keys(keys, existing)
            now = int(time.time())
            if enrollment:
                facts = verify_both(GitHub(), cfg, keys, enrollment=enrollment,
                                    audit=True, persist=False, now=now)
                check_origin(cfg)
            else:
                facts = verify_both(GitHub(), cfg, keys, audit=True, persist=False, now=now)
            if (old and "approvers" in old and old["workstation"] == cfg["workstation"]
                    and binding(old) == binding(cfg)):
                cfg["approvers"] = old["approvers"]
            if old == cfg and all(pem is not None for pem in existing.values()):
                compare_keys(keys, get_keys(keychain, cfg), require_present=True)
                if snapshot(store)[0] != cfg:
                    raise Failure("Привязка изменилась. Повторите подключение.")
                target = binding(cfg)
                if target is not None and isinstance(facts, dict):
                    gh_audit.confirm(cfg, target, facts, now=now)
                return
            with store.stage(cfg, previous, lock) as pending:
                install_keys(keychain, cfg, keys, existing, pending)
            target = binding(cfg)
            if target is not None and isinstance(facts, dict):
                gh_audit.confirm(cfg, target, facts, now=now)


def current_snapshot():
    check_parameters(os.environ)
    store = Store("github")
    cfg, previous = snapshot(store)
    if cfg is None:
        raise Failure("Локальная привязка не найдена. Сначала запустите gh:apps:connect.")
    check_origin(cfg)
    return cfg, previous, store


def current():
    return current_snapshot()[0]


def verify_current(cfg):
    with Keychain() as keychain:
        keys = get_keys(keychain, cfg)
        for role, pem in keys.items():
            if pem is None:
                raise Failure(f"{role}: запись Keychain не найдена.")
        verify_both(GitHub(), cfg, keys)


def status():
    cfg = current()
    verify_current(cfg)
    return binding(cfg)


def audit_apps():
    cfg = current()
    record = binding(cfg)
    if not record:
        raise Failure("Сначала подтвердите ID и видимость репозитория через gh:apps:connect.")
    with Keychain() as keychain:
        keys = get_keys(keychain, cfg)
        for role, pem in keys.items():
            if pem is None:
                raise Failure(f"{role}: запись Keychain не найдена.")
        verify_both(GitHub(), cfg, keys, audit=True, now=int(time.time()))
    return record


def ensure_audit_refresh(cfg, record):
    now = int(time.time())
    confirmation = gh_audit.require_confirmation(cfg, record, now=now)
    if now < confirmation["refresh_at"]:
        return confirmation
    with Keychain() as keychain:
        keys = get_keys(keychain, cfg)
        for role, pem in keys.items():
            if pem is None:
                raise Failure(f"{role}: запись Keychain не найдена.")
        try:
            verify_both(GitHub(), cfg, keys, audit=True, now=now)
        except TemporaryFailure as exc:
            print("Аудит приватности: обновление отложено до срока ограничения. "
                  "Прежнее подтверждение действует до исходной границы.", file=sys.stderr)
            gh_audit.require_confirmation(cfg, record, now=now)
            return exc
    return gh_audit.require_confirmation(cfg, record, now=now)


def approvers(data):
    cfg, previous, store = current_snapshot()
    record = binding(cfg)
    if not record:
        raise Failure("Сначала подтвердите ID и видимость репозитория через gh:apps:connect.")
    if data:
        if (data.keys() != {"repo_id", "confirmed", "approvers"} or data["confirmed"] is not True
                or not positive_id(data["repo_id"]) or data["repo_id"] != record["repo_id"]):
            raise Failure("Для замены передайте только текущий repo_id, confirmed: true и approvers.")
        gh_approvers.validate(data["approvers"], record["owner_id"], record["bots"])
        with handle_sigterm(), store.locked() as lock:
            store.check_write(previous, lock)
            verify_current(cfg)
            check_origin(cfg)
            cfg["approvers"] = data["approvers"]
            with store.stage(cfg, previous, lock) as pending:
                pending.install()
    return {"repo_id": record["repo_id"], "owner_id": record["owner_id"], "approvers": cfg.get("approvers", [])}


def workflow(command):
    try:
        raw = sys.stdin.buffer.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024:
            raise ValueError
        data = strict_json(raw)
        if not isinstance(data, dict):
            raise ValueError
    except (ValueError, RecursionError):
        raise Failure("Передайте в stdin один объект JSON в UTF-8 без повторов полей, до 1 МиБ.") from None

    workflows = data.get("workflows", False)
    if type(workflows) is not bool or ("workflows" in data and command not in ("push", "merge")):
        raise Failure("Параметр workflows допускает только true или false для push и merge.")
    if command == "approvers":
        print(json.dumps(approvers(data)))
        return
    if "approvers" in data or "permissions" in data:
        raise Failure("Настраивайте права допуска только через gh:approvers:configure.")
    if command == "preview-issue":
        from gh_issues import proposal
        print(json.dumps(proposal(data), ensure_ascii=False))
        return
    cfg = current()
    record = binding(cfg)
    if not record:
        raise Failure("Повторите gh:apps:connect с GH_APPS_CONFIRM_ID и GH_APPS_CONFIRM_VISIBILITY.")
    if command in RELEASE:
        from release import run
    elif command in ("commit", "push"):
        from gh_git import run
    elif command in ("pr", "request-review", "review", "issue-resolve-thread", "merge"):
        from gh_pr import run
    else:
        from gh_issues import run

    execute(cfg, record, run, command, data, local=command == "commit", workflows=workflows)


WRITE_SIDE = {"create-issue", "pause", "resume", "manage-issue", "assign", "commit", "push",
              "pr", "request-review", "review", "issue-resolve-thread", "merge", "release-publish"}


def execute(cfg, record, run, command, data, *, local, workflows=False):
    client = token = None
    role = None
    facts = {}
    write_command = command in WRITE_SIDE or (
        command in ("issue-approve", "issue-revoke") and data.get("confirm") is True)
    if write_command:
        gh_audit.require_confirmation(cfg, record, now=int(time.time()))
    if not local:
        if sys.platform != "darwin":
            raise Failure("Для этих команд нужен macOS Keychain.")
        role = "code-review" if command == "review" else "develop"
        with Keychain() as keychain:
            pem = keychain.query(cfg["apps"][role]["credentials"]["macos_keychain"]["service"])
            if pem is None:
                raise Failure(f"{role}: запись Keychain не найдена.")
            client = GitHub()
            try:
                verify_args = dict(target=record, merge=command == "merge",
                                   workflows=workflows, review=command == "review",
                                   audit=False, facts=facts)
                if command in RELEASE:
                    verify_args["required"] = RELEASE_READ
                _, _, _, token = verify_role(client, cfg, role, pem, **verify_args)
            except Failure as exc:
                if isinstance(exc, PrivacyViolation):
                    gh_audit.invalidate()
                raise with_role(exc, role) from None
        if current() != cfg:
            raise Failure("Привязка изменилась. Повторите проверку.")
        if write_command:
            confirmation = gh_audit.require_confirmation(cfg, record, now=int(time.time()))
            gh_audit.require_role_facts(confirmation, role, facts)
        else:
            try:
                confirmation = gh_audit.require_confirmation(cfg, record, now=int(time.time()))
                gh_audit.require_role_facts(confirmation, role, facts)
            except Failure:
                pass

    def write_guard():
        confirmation = gh_audit.require_confirmation(cfg, record, now=int(time.time()))
        if role is not None and facts:
            gh_audit.require_role_facts(confirmation, role, facts)

    budget_base = (f"installation:{facts['installation_id']}"
                   if isinstance(facts.get("installation_id"), int) else None)
    api = API(record, client, token, approvers=cfg.get("approvers", []), write_guard=write_guard,
              budget_base=budget_base, budget_role=role)
    try:
        if command in ("assign", "commit", "push", "pr", "request-review", "review",
                       "issue-resolve-thread", "merge"):
            from reconciliation import guarded_write
            result = guarded_write(api, command, data, run)
        else:
            result = run(api, command, data)
        output = json.dumps(result, allow_nan=False, ensure_ascii=False)
    except Failure as exc:
        if token and token in str(exc):
            raise Failure("Не удалось выполнить команду GitHub. Проверьте привязку.") from None
        raise
    if token and token in output:
        raise Failure("Небезопасный ответ. Проверьте команду GitHub.")
    print(output)


def main(argv):
    if len(argv) != 1 or argv[0] not in ("connect-apps", "status", "audit", *WORKFLOW):
        print("Использование: gh-cli.py {connect-apps|status|audit|" + "|".join(WORKFLOW) + "}",
              file=sys.stderr)
        return 2
    if os.environ.get("GH_BACKGROUND") == "1" and argv[0] in (
            "status", "queue", "issue", "release-check", "backlog-issues"):
        with gh_budget.observation():
            return guarded(invoke, argv[0])
    return guarded(invoke, argv[0])


def invoke(command):
    if sys.platform != "darwin" and command not in ("commit", "preview-issue"):
        raise Failure("Для этих команд нужен macOS Keychain.")
    if command == "connect-apps":
        connect_apps()
        print("Обе роли проверены и привязаны к Keychain. Исходные PEM не удалены.")
    elif command == "status":
        record = status()
        if record:
            print(f"develop и code-review: подтверждены {record['repo']}, "
                  f"ID {record['repo_id']}, {record['visibility']}.")
        else:
            print("develop и code-review: доступ к одному приватному репозиторию подтверждён. "
                  "Для новых команд повторите gh:apps:connect с подтверждением ID и видимости.")
        for line in gh_budget.describe():
            print(line)
    elif command == "audit":
        record = audit_apps()
        print(f"develop и code-review: аудит приватности подтверждён {record['repo']}, "
              f"ID {record['repo_id']}, {record['visibility']}.")
    else:
        workflow(command)


def guarded(action, *args):
    try:
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        action(*args)
        return 0
    except Failure as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
    except KeyboardInterrupt:
        print("Проверка прервана.", file=sys.stderr)
        return 130
    except Terminated:
        signal.signal(signal.SIGTERM, signal.SIG_DFL)
        signal.raise_signal(signal.SIGTERM)
        return 128 + signal.SIGTERM
    except Exception:
        # Исключения библиотек могут включать путь к ключу или заголовок запроса.
        print("Не удалось завершить команду. Проверьте права на локальные файлы и системные зависимости.",
              file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
