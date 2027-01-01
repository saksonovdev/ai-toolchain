"""Автономная проверка main для таймера. Использует только стандартную библиотеку.

Действие таймера встраивает этот текст вместе с gh_budget_core.py.
Запросы к GitHub авторизуются ролью code-review через Keychain, а общий
бюджет хранится в доверенной копии и не содержит секретов.
"""

import base64
import ctypes
import fcntl
import json
import os
import re
import stat
import subprocess
import sys
import time
import urllib.error
import urllib.request

try:
    from gh_budget_core import *
except ImportError:
    pass

_core_reserve = reserve
_core_complete = complete
_core_release = release

REPO_OWNER = "saksonovdev"
REPO_NAME = "ai-toolchain"
REPO_ID = 1483171763
OWNER_ID = 226251363
ROLE = "code-review"
ACCOUNT = b"github-app-private-key"
PEM_LIMIT = 32 * 1024
SAFE_ENV = {"PATH": "/usr/bin:/bin", "LC_ALL": "C"}
FLAGS = os.O_NOFOLLOW | os.O_NONBLOCK
QUOTA_DIR = os.path.join(".local", "config", "github-quota")
QUOTA_FILE = "manifest.json"
QUOTA_LOCK = "manifest.json.lock"


class CheckFailure(Exception):
    pass


def utc_text(until):
    return time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(until))


def check_directory(path):
    info = os.lstat(path)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid():
        raise CheckFailure("Проверьте каталог локальных данных GitHub.")
    if stat.S_IMODE(info.st_mode) & 0o077:
        raise CheckFailure("Запретите посторонний доступ к локальным данным GitHub.")
    return info


def read_manifest():
    base = os.path.join(".local", "config", "github")
    check_directory(".local")
    check_directory(os.path.join(".local", "config"))
    check_directory(base)
    fd = os.open(os.path.join(base, "manifest.json"), os.O_RDONLY | FLAGS)
    try:
        info = os.fstat(fd)
        if (info.st_uid != os.geteuid() or not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o600):
            raise CheckFailure("Проверьте локальную привязку GitHub Apps.")
        with os.fdopen(os.dup(fd), "rb") as stream:
            raw = stream.read(1024 * 1024 + 1)
    finally:
        os.close(fd)
    if len(raw) > 1024 * 1024:
        raise CheckFailure("Проверьте локальную привязку GitHub Apps.")
    try:
        cfg = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeError):
        raise CheckFailure("Проверьте локальную привязку GitHub Apps.") from None
    return validate_manifest(cfg)


def validate_manifest(cfg):
    try:
        repository = cfg["repository"]
        workflow = cfg["context"]["workflow"]
        app = cfg["apps"][ROLE]
        service = app["credentials"]["macos_keychain"]["service"]
        app_id = app["app_id"]
        owner = repository["owner"]
        name = repository["name"]
    except (KeyError, TypeError):
        raise CheckFailure("Проверьте локальную привязку GitHub Apps.") from None
    if (owner != REPO_OWNER or name != REPO_NAME
            or workflow.get("repo") != f"{REPO_OWNER}/{REPO_NAME}"
            or workflow.get("repo_id") != REPO_ID or workflow.get("owner_id") != OWNER_ID
            or workflow.get("visibility") not in ("public", "private")
            or workflow.get("app_ids", {}).get(ROLE) != app_id
            or not isinstance(app_id, str) or not re.fullmatch(r"[1-9][0-9]{0,18}", app_id)
            or not isinstance(service, str)
            or not re.fullmatch(r"gh/saksonovdev/ai-toolchain/code-review/[a-z0-9][a-z0-9._-]{0,62}/key-01", service)):
        raise CheckFailure("Проверьте привязку GitHub Apps для проверки main.")
    return int(app_id), service


def bind(lib, name, args, result=ctypes.c_int32):
    function = getattr(lib, name)
    function.argtypes = args
    function.restype = result
    return function


class Keychain:
    NOT_FOUND = -25300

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
        self.default = p()

    def __enter__(self):
        if self.interaction(False) != 0 or self.copy_default(ctypes.byref(self.default)) != 0:
            raise CheckFailure("Не удалось открыть связку Keychain по умолчанию.")
        return self

    def __exit__(self, *_):
        if self.default:
            self.release(self.default)

    def query(self, label):
        service = label.encode("ascii")
        length, data = ctypes.c_uint32(), ctypes.c_void_p()
        result = self.read(
            self.default, len(service), service, len(ACCOUNT), ACCOUNT,
            ctypes.byref(length), ctypes.byref(data), None)
        if result == self.NOT_FOUND:
            return None
        if result != 0:
            raise CheckFailure("Не удалось прочитать запись Keychain для проверки main.")
        try:
            if not data or not 0 < length.value <= PEM_LIMIT:
                raise CheckFailure("Запись Keychain не содержит ожидаемый PEM.")
            return ctypes.string_at(data, length.value)
        finally:
            if data:
                self.free(None, data)


def read_pem(service):
    with Keychain() as keychain:
        pem = keychain.query(service)
    if pem is None or not pem.startswith(b"-----BEGIN ") or b"PRIVATE KEY-----" not in pem:
        raise CheckFailure("Проверьте запись Keychain для проверки main.")
    return pem


def jwt_part(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=")


def sign(pem, message):
    read_end, write_end = os.pipe()
    try:
        try:
            os.write(write_end, message)
        finally:
            os.close(write_end)
        result = subprocess.run(
            ["/usr/bin/openssl", "dgst", "-sha256", "-sign", "/dev/stdin",
             "-passin", "pass:", "-sigopt", "rsa_padding_mode:pkcs1", f"/dev/fd/{read_end}"],
            input=pem, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, pass_fds=(read_end,),
            env={**SAFE_ENV, "OPENSSL_CONF": "/dev/null"}, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        raise CheckFailure("Не удалось подписать JWT для проверки main.") from None
    finally:
        os.close(read_end)
    if result.returncode or not result.stdout:
        raise CheckFailure("Не удалось подписать JWT для проверки main.")
    return result.stdout


def app_jwt(app_id, pem):
    now = int(time.time())
    message = jwt_part(b'{"alg":"RS256","typ":"JWT"}') + b"." + jwt_part(
        json.dumps({"iss": str(app_id), "iat": now - 60, "exp": now + 540}).encode("ascii"))
    return (message + b"." + jwt_part(sign(pem, message))).decode("ascii")


def ensure_quota_directory():
    path = os.getcwd()
    for part in (".local", "config", "github-quota"):
        path = os.path.join(path, part)
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            os.mkdir(path, 0o700)
            info = os.lstat(path)
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid():
            raise CheckFailure("Проверьте каталог бюджета GitHub.")
        if stat.S_IMODE(info.st_mode) & 0o077:
            raise CheckFailure("Запретите посторонний доступ к каталогу бюджета GitHub.")


class BudgetLock:
    def __enter__(self):
        ensure_quota_directory()
        directory = os.open(QUOTA_DIR, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            check_directory(QUOTA_DIR)
            try:
                fd = os.open(QUOTA_LOCK, os.O_CREAT | os.O_EXCL | FLAGS, 0o600, dir_fd=directory)
            except FileExistsError:
                fd = os.open(QUOTA_LOCK, os.O_RDONLY | FLAGS, dir_fd=directory)
            info = os.fstat(fd)
            if (info.st_uid != os.geteuid() or not stat.S_ISREG(info.st_mode)
                    or info.st_nlink > 1 or stat.S_IMODE(info.st_mode) != 0o600):
                os.close(fd)
                raise CheckFailure("Проверьте блокировку бюджета GitHub.")
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                os.close(fd)
                raise CheckFailure("Бюджет GitHub занят другим процессом. Повторите такт позже.") from None
            self.fd = fd
            self.directory = directory
        except BaseException:
            os.close(directory)
            raise
        return self

    def __exit__(self, *_):
        try:
            fcntl.flock(self.fd, fcntl.LOCK_UN)
        finally:
            os.close(self.fd)
            os.close(self.directory)


def load_state(now):
    try:
        info = os.lstat(QUOTA_DIR)
    except FileNotFoundError:
        return new_state(now)
    if not stat.S_ISDIR(info.st_mode):
        raise CheckFailure("Проверьте каталог бюджета GitHub.")
    try:
        fd = os.open(os.path.join(QUOTA_DIR, QUOTA_FILE), os.O_RDONLY | FLAGS)
    except FileNotFoundError:
        return new_state(now)
    try:
        info = os.fstat(fd)
        if (info.st_uid != os.geteuid() or not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o600):
            raise CheckFailure("Проверьте запись бюджета GitHub.")
        with os.fdopen(os.dup(fd), "rb") as stream:
            raw = stream.read(1024 * 1024 + 1)
    finally:
        os.close(fd)
    if len(raw) > 1024 * 1024:
        raise CheckFailure("Проверьте запись бюджета GitHub.")
    try:
        data = json.loads(raw.decode("utf-8"))
        state = migrate(data, now)
    except (ValueError, UnicodeError, BudgetError):
        raise CheckFailure("Проверьте запись бюджета GitHub.") from None
    if now < state["observed_at"]:
        raise CheckFailure("Часы рабочего места откатились. Проверка main остановлена.")
    return state


def save_state(state):
    payload = json.dumps(state, ensure_ascii=False, sort_keys=True).encode("utf-8")
    directory = os.open(QUOTA_DIR, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    temp = ".tmp-" + os.urandom(8).hex()
    try:
        fd = os.open(temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600, dir_fd=directory)
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, QUOTA_FILE, src_dir_fd=directory, dst_dir_fd=directory)
        os.fsync(directory)
    except OSError:
        try:
            os.unlink(temp, dir_fd=directory)
        except OSError:
            pass
        raise CheckFailure("Не удалось сохранить бюджет GitHub.") from None
    finally:
        os.close(directory)


def budget_reserve(scope, now):
    with BudgetLock():
        state = load_state(now)
        try:
            reservation = _core_reserve(state, scope, now, ROLE)
        except BudgetBlocked as exc:
            try:
                save_state(state)
            except CheckFailure:
                pass
            raise CheckFailure(str(exc)) from None
        except BudgetError as exc:
            raise CheckFailure(str(exc)) from None
        save_state(state)
        return reservation


def budget_complete(reservation, outcome, now):
    with BudgetLock():
        state = load_state(now)
        payload = dict(outcome)
        payload.setdefault("role", ROLE)
        before = state["scopes"].get(reservation["scope"])
        errors_before = before["errors"] if before is not None else 0
        try:
            _core_complete(state, reservation, payload, now)
        except BudgetError as exc:
            raise CheckFailure(str(exc)) from None
        after = state["scopes"].get(reservation["scope"])
        errors_after = after["errors"] if after is not None else 0
        result = dict(after) if after is not None else None
        save_state(state)
    if payload.get("kind") == "temporary" and errors_after >= 3 and errors_before < 3:
        print("main: GitHub недоступен после трёх ошибок.", file=sys.stderr)
    if payload.get("kind") == "success" and errors_before > 0:
        print("main: доступ восстановлен.", file=sys.stderr)
    return result


def budget_release(reservation, now):
    with BudgetLock():
        state = load_state(now)
        try:
            changed = _core_release(state, reservation, now)
        except BudgetError as exc:
            raise CheckFailure(str(exc)) from None
        if changed:
            save_state(state)


def header_value(headers, name):
    try:
        value = headers.get(name)
    except AttributeError:
        return None
    return value if isinstance(value, str) else None


def failure_for(status, meta, step, recorded_until=0):
    message = f"{step}: неожиданный HTTP {status} от GitHub."
    if status in (403, 429):
        remaining = meta.get("remaining")
        source = "header" if remaining is not None or meta.get("reset") is not None else "none"
        suffix = f" Остаток: {remaining if remaining is not None else 'неизвестен'} (источник: {source})."
        until = meta.get("until") or recorded_until
        if until:
            suffix += f" Следующая проверка после {utc_text(until)}."
        message += suffix
    raise CheckFailure(message)


def api_call(step, method, path, credential, scope, expected=200, payload=None):
    url = "https://api.github.com" + path
    now = int(time.time())
    reservation = budget_reserve(scope, now)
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
    outcome = {"kind": "temporary", "status": 0, "until": 0}
    sent = False
    try:
        request = urllib.request.Request(url, data=body, headers=headers, method=method)
        sent = True
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                if response.url != url:
                    raise CheckFailure("GitHub перенаправил запрос проверки main.")
                status = getattr(response, "status", getattr(response, "code", 200))
                response_now = int(time.time())
                meta = parse_meta(response.headers, status, response_now)
                kind, _ = classify(status, expected, meta, response_now)
                outcome = {**meta, "kind": kind, "status": status}
                recorded = budget_complete(reservation, outcome, response_now)
                if status != expected:
                    failure_for(status, meta, step, (recorded or {}).get("until", 0))
                if expected == 404:
                    return None
                raw = response.read(1024 * 1024 + 1)
                if len(raw) > 1024 * 1024:
                    raise CheckFailure("Неполный ответ GitHub при проверке main.")
                return json.loads(raw.decode("utf-8"))
        except urllib.error.HTTPError as exc:
            status = exc.code
            response_now = int(time.time())
            meta = parse_meta(exc.headers, status, response_now)
            kind, _ = classify(status, expected, meta, response_now)
            outcome = {**meta, "kind": kind, "status": status}
            recorded = budget_complete(reservation, outcome, response_now)
            if status == expected:
                return None
            failure_for(status, meta, step, (recorded or {}).get("until", 0))
    except CheckFailure:
        raise
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        if sent and outcome.get("kind") == "temporary":
            outcome = {"kind": "temporary", "until": 0, "status": 0, "role": ROLE}
            try:
                budget_complete(reservation, outcome, int(time.time()))
            except CheckFailure:
                pass
        raise CheckFailure(f"{step}: временная ошибка сети GitHub.") from None
    except (ValueError, UnicodeError):
        if sent and outcome.get("kind") == "temporary":
            outcome = {"kind": "temporary", "until": 0, "status": 0, "role": ROLE}
            try:
                budget_complete(reservation, outcome, int(time.time()))
            except CheckFailure:
                pass
        raise CheckFailure(f"{step}: ошибка формата ответа GitHub.") from None


AUDIT_FILE = os.path.join(".local", "config", "github-audit", "manifest.json")


def read_installation_id(app_id):
    try:
        info = os.lstat(".local/config/github-audit")
    except FileNotFoundError:
        return None
    check_directory(".local/config/github-audit")
    try:
        fd = os.open(AUDIT_FILE, os.O_RDONLY | FLAGS)
    except FileNotFoundError:
        return None
    try:
        info = os.fstat(fd)
        if (info.st_uid != os.geteuid() or not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o600):
            raise CheckFailure("Проверьте запись подтверждения аудита GitHub Apps.")
        with os.fdopen(os.dup(fd), "rb") as stream:
            raw = stream.read(1024 * 1024 + 1)
    finally:
        os.close(fd)
    if len(raw) > 1024 * 1024:
        raise CheckFailure("Проверьте запись подтверждения аудита GitHub Apps.")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeError):
        raise CheckFailure("Проверьте запись подтверждения аудита GitHub Apps.") from None
    if not isinstance(data, dict) or data.get("state") != "confirmed":
        return None
    binding = data.get("binding")
    apps = data.get("apps")
    if (not isinstance(binding, dict) or binding.get("repo_id") != REPO_ID
            or not isinstance(binding.get("app_ids"), dict)
            or binding["app_ids"].get(ROLE) != str(app_id)
            or not isinstance(apps, dict) or not isinstance(apps.get(ROLE), dict)):
        return None
    installation_id = apps[ROLE].get("installation_id")
    return installation_id if type(installation_id) is int and installation_id > 0 else None


def check_known_restriction(scope, now):
    with BudgetLock():
        state = load_state(now)
        try:
            restrict_state = state
            require_restricted(restrict_state, scope, now, role=ROLE)
        except BudgetBlocked as exc:
            raise CheckFailure(str(exc)) from None
        except BudgetError as exc:
            raise CheckFailure(str(exc)) from None


def check_main(expected_sha):
    app_id, service = read_manifest()
    now = int(time.time())
    known_installation = read_installation_id(app_id)
    if known_installation is not None:
        check_known_restriction(f"installation:{known_installation}:rest", now)
    pem = read_pem(service)
    jwt = app_jwt(app_id, pem)
    app_scope = f"app:{app_id}:rest"
    installation = api_call("Установка приложения", "GET",
                            f"/repos/{REPO_OWNER}/{REPO_NAME}/installation", jwt, app_scope)
    try:
        installation_id = installation["id"]
        account = installation["account"]
    except (KeyError, TypeError):
        raise CheckFailure("Неполные данные установки GitHub при проверке main.") from None
    if (type(installation_id) is not int or installation_id <= 0
            or installation.get("app_id") != app_id
            or installation.get("repository_selection") != "selected"
            or installation.get("suspended_at") is not None
            or not isinstance(account, dict) or account.get("login", "").lower() != REPO_OWNER
            or account.get("type") != "User"):
        raise CheckFailure("Проверьте установку GitHub App для main.")
    rights = {"metadata": "read", "contents": "read"}
    granted = installation.get("permissions")
    if not isinstance(granted, dict):
        raise CheckFailure("GitHub не подтвердил права установки для проверки main.")
    missing = sorted(f"{key}: {value}" for key, value in rights.items()
                     if granted.get(key) != value)
    if missing:
        raise CheckFailure(
            "code-review: для проверки main нужны права GitHub App: "
            + ", ".join(missing)
            + ". Владелец выдаёт их отдельным решением; команда новых прав не предоставляет."
        )
    minted = api_call("Токен установки", "POST",
                      f"/app/installations/{installation_id}/access_tokens", jwt, app_scope,
                      expected=201, payload={"repository_ids": [REPO_ID], "permissions": rights})
    try:
        token = minted["token"]
        permissions = minted["permissions"]
        selection = minted.get("repository_selection", "selected")
    except (KeyError, TypeError):
        raise CheckFailure("Неполные данные токена GitHub для проверки main.") from None
    if (permissions != rights or selection != "selected"
            or not isinstance(token, str) or not re.fullmatch(r"ghs_[A-Za-z0-9_.-]{1,8192}", token)):
        raise CheckFailure("GitHub не подтвердил минимальные права для проверки main.")
    scope = f"installation:{installation_id}:rest"
    branch = api_call("Проверка main", "GET",
                      f"/repos/{REPO_OWNER}/{REPO_NAME}/branches/main", token, scope)
    try:
        name = branch["name"]
        protected = branch["protected"]
        sha = branch["commit"]["sha"]
    except (KeyError, TypeError):
        raise CheckFailure("Неполные данные защищённой main.") from None
    if name != "main" or protected is not True or sha != expected_sha:
        raise CheckFailure("Проверьте SHA и защиту main на GitHub")


def check():
    if len(sys.argv) != 2:
        raise CheckFailure("Не указан проверяемый SHA main.")
    check_main(sys.argv[1])


try:
    check()
except CheckFailure as exc:
    print(f"Ошибка: {exc}", file=sys.stderr)
    sys.exit(1)
