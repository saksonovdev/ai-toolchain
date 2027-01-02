"""Подтверждение приватности GitHub Apps и срок ограничения анонимной квоты."""

import contextlib
import os
from pathlib import Path
import re
import time

from gh_api import RateLimited, TemporaryFailure
import gh_budget
import gh_budget_core as budget_core
from local_config import (FLAGS, MANIFEST, Failure, Store, at, checked, decode, directory, git,
                          require_checkout, storage_errors, unchanged)


AUDIT_SERVICE = "github-audit"
QUOTA_SERVICE = "github-quota"
AUDIT_SCHEMA = 1
QUOTA_SCHEMA = 1
TTL = 24 * 60 * 60
REFRESH = 12 * 60 * 60
SCOPE = "anonymous:api.github.com"
ROLES = ("develop", "code-review")
REASONS = ("rate-limited", "remaining-zero", "temporary")
APP_ID = re.compile(r"[1-9][0-9]{0,18}")
SLUG = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,99}")
APP_KEYS = {"app_id", "slug", "installation_id", "repository_id", "owner_id",
            "repository_selection", "permissions", "bot"}
BINDING_KEYS = {"binding_version", "manifest_schema", "repo", "repo_id", "owner_id",
                "visibility", "origin", "workstation", "app_ids", "bots"}
CONFIRMED_KEYS = {"schema_version", "state", "binding", "checked_at", "refresh_at",
                  "expires_at", "observed_at", "apps"}
INVALID_KEYS = {"schema_version", "state", "observed_at"}


def utc(until):
    return time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(until))


def positive(value):
    return type(value) is int and 0 < value < 2**63


def nonnegative(value):
    return type(value) is int and 0 <= value < 2**63


def trusted_root():
    result = git("rev-parse", "--path-format=absolute", "--git-common-dir")
    if result.returncode:
        raise Failure("Не удалось определить доверенную копию Git.")
    try:
        raw = result.stdout.decode("utf-8").strip()
        common = Path(raw)
        if not common.is_absolute() or common.name != ".git":
            raise ValueError
        root = common.parent.resolve(strict=True)
        if not root.is_dir() or root.is_symlink() or not (root / ".git").exists():
            raise ValueError
    except (ValueError, OSError, UnicodeError):
        raise Failure("Проверьте доверенную копию Git.") from None
    return root


@contextlib.contextmanager
def trusted():
    root = trusted_root()
    previous = Path.cwd()
    if previous != root:
        os.chdir(root)
    try:
        yield
    finally:
        if Path.cwd() != previous:
            os.chdir(previous)


def _save(store, lock, previous, data):
    with store.stage(data, previous, lock) as staged:
        staged.install()
    os.fsync(lock[0])


def raw_snapshot(store):
    with storage_errors():
        require_checkout()
    with storage_errors(), directory(store.parts) as parent:
        if parent is None or at(parent, MANIFEST) is None:
            return None, None
        fd = os.open(MANIFEST, os.O_RDONLY | FLAGS, dir_fd=parent)
        with os.fdopen(fd, "rb") as stream:
            info = checked(fd, manifest_parent=parent)
            data = stream.read()
            unchanged(parent, MANIFEST, info)
            return data, info


def decode_old(raw, validator):
    if raw is None:
        return None
    try:
        data = decode(raw)
        validator(data)
        return data
    except Failure:
        return None


def valid_bot(bot):
    return (isinstance(bot, dict) and set(bot) == {"id", "login"}
            and positive(bot.get("id")) and isinstance(bot.get("login"), str)
            and re.fullmatch(r".+\[bot\]", bot["login"]) is not None)


def valid_permissions(value):
    return (isinstance(value, dict) and bool(value)
            and all(isinstance(k, str) and re.fullmatch(r"[a-z_]+", k)
                    and isinstance(v, str) and v in ("read", "write", "admin")
                    for k, v in value.items()))


def valid_app(app):
    return (isinstance(app, dict) and set(app) == APP_KEYS
            and isinstance(app.get("app_id"), str) and APP_ID.fullmatch(app["app_id"]) is not None
            and isinstance(app.get("slug"), str) and SLUG.fullmatch(app["slug"]) is not None
            and positive(app.get("installation_id")) and positive(app.get("repository_id"))
            and positive(app.get("owner_id"))
            and app.get("repository_selection") == "selected"
            and valid_permissions(app.get("permissions")) and valid_bot(app.get("bot")))


def valid_binding(value):
    if not isinstance(value, dict) or set(value) != BINDING_KEYS:
        return False
    bot_values = value.get("bots")
    return (
        positive(value.get("binding_version")) and value["binding_version"] == 1
        and positive(value.get("manifest_schema")) and positive(value.get("repo_id"))
        and positive(value.get("owner_id"))
        and isinstance(value.get("repo"), str) and value["repo"]
        and value.get("visibility") in ("public", "private")
        and isinstance(value.get("origin"), str) and value["origin"]
        and isinstance(value.get("workstation"), str) and value["workstation"]
        and isinstance(value.get("app_ids"), dict) and set(value["app_ids"]) == set(ROLES)
        and all(isinstance(v, str) and APP_ID.fullmatch(v) for v in value["app_ids"].values())
        and len(set(value["app_ids"].values())) == len(ROLES)
        and isinstance(bot_values, dict) and set(bot_values) == set(ROLES)
        and all(valid_bot(bot) for bot in bot_values.values())
    )


def validate_audit(data):
    message = "Проверьте запись подтверждения приватности GitHub Apps."
    if not isinstance(data, dict) or type(data.get("schema_version")) is not int:
        raise Failure(message)
    if data["schema_version"] != AUDIT_SCHEMA:
        raise Failure(message)
    if data.get("state") == "invalidated":
        if (set(data) != INVALID_KEYS or not nonnegative(data.get("observed_at"))):
            raise Failure(message)
        return data
    if data.get("state") != "confirmed" or set(data) != CONFIRMED_KEYS:
        raise Failure(message)
    if (not nonnegative(data.get("observed_at")) or not positive(data.get("checked_at"))
            or data["observed_at"] < data["checked_at"]
            or data.get("refresh_at") != data["checked_at"] + REFRESH
            or data.get("expires_at") != data["checked_at"] + TTL
            or not valid_binding(data.get("binding"))):
        raise Failure(message)
    apps = data.get("apps")
    if (not isinstance(apps, dict) or set(apps) != set(ROLES)
            or not all(valid_app(app) for app in apps.values())):
        raise Failure(message)
    return data


def validate_quota(data):
    message = "Проверьте запись ограничения квоты GitHub."
    try:
        budget_core.migrate(data, data.get("observed_at", 0) if isinstance(data, dict) else 0)
    except budget_core.BudgetError:
        raise Failure(message) from None
    return data


def binding_skeleton(cfg, record):
    repository = cfg["repository"]
    try:
        return {
            "binding_version": 1,
            "manifest_schema": cfg["schema_version"],
            "repo": record["repo"],
            "repo_id": record["repo_id"],
            "owner_id": record["owner_id"],
            "visibility": record["visibility"],
            "origin": record["origin"],
            "workstation": cfg["workstation"],
            "app_ids": dict(record["app_ids"]),
            "bots": {role: dict(record["bots"][role]) for role in ROLES},
        }
    except (KeyError, TypeError, AttributeError):
        raise Failure("Проверьте привязку GitHub Apps.") from None


def app_facts(facts):
    return {key: facts[key] for key in APP_KEYS}


def require_confirmation(cfg, record, *, now=None):
    with trusted():
        raw, _ = raw_snapshot(Store(AUDIT_SERVICE))
        now = int(time.time()) if now is None else int(now)
    if raw is None:
        raise Failure("Подтверждение аудита приватности не найдено. Выполните task gh:apps:audit.")
    try:
        data = decode(raw)
        validate_audit(data)
    except Failure:
        raise Failure("Запись подтверждения аудита повреждена. Выполните task gh:apps:audit.") from None
    if data["state"] != "confirmed":
        raise Failure("Подтверждение аудита приватности отменено. Выполните task gh:apps:audit.")
    if data["binding"] != binding_skeleton(cfg, record):
        raise Failure("Привязка GitHub Apps изменилась. Выполните task gh:apps:audit.")
    if now < data["observed_at"]:
        raise Failure("Часы рабочего места откатились. Проверьте время и выполните task gh:apps:audit.")
    if now >= data["expires_at"]:
        mark_observed(now)
        raise Failure("Срок подтверждения аудита приватности истёк. Выполните task gh:apps:audit.")
    return data


def require_role_facts(confirmation, role, facts):
    if role not in ROLES or role not in confirmation["apps"]:
        raise Failure("Проверьте роль в подтверждении аудита приватности.")
    actual = app_facts(facts)
    if not valid_app(actual) or confirmation["apps"][role] != actual:
        raise Failure(
            f"{role}: аудит приватности не совпадает с текущей установкой. Выполните task gh:apps:audit."
        )


def mark_observed(now):
    with trusted():
        store = Store(AUDIT_SERVICE)
        with store.locked() as lock:
            raw, previous = raw_snapshot(store)
            data = decode_old(raw, validate_audit)
            if data is None or data["state"] != "confirmed" or data["observed_at"] >= now:
                return
            data["observed_at"] = now
            _save(store, lock, previous, data)


def check_rollback(now=None):
    with trusted():
        raw, _ = raw_snapshot(Store(AUDIT_SERVICE))
        now = int(time.time()) if now is None else int(now)
    data = decode_old(raw, validate_audit)
    if data is not None and data["observed_at"] > now:
        raise Failure("Часы рабочего места откатились. Проверка приватности остановлена.")


def _previous_observed(data):
    return data["observed_at"] if data is not None else 0


def confirm(cfg, record, facts, *, now=None):
    binding = binding_skeleton(cfg, record)
    apps = {}
    for role in ROLES:
        if role not in facts:
            raise Failure("Для подтверждения аудита нужны обе роли.")
        facts_role = facts[role]
        if facts_role.get("app_id") != record["app_ids"][role]:
            raise Failure(f"{role}: App ID не совпадает с привязкой.")
        if facts_role.get("bot") != {role_key: record["bots"][role][role_key] for role_key in ("id", "login")}:
            raise Failure(f"{role}: бот не совпадает с привязкой.")
        app = app_facts(facts_role)
        if (app.get("repository_id") != record["repo_id"] or app.get("owner_id") != record["owner_id"]
                or not valid_app(app)):
            raise Failure(f"{role}: установка не совпадает с привязкой.")
        apps[role] = app
    with trusted():
        store = Store(AUDIT_SERVICE)
        with store.locked() as lock:
            raw, previous = raw_snapshot(store)
            now = int(time.time()) if now is None else int(now)
            old = decode_old(raw, validate_audit)
            if old is not None and _previous_observed(old) > now:
                raise Failure("Часы рабочего места откатились. Подтверждение не записано.")
            observed = max(now, _previous_observed(old))
            data = {
                "schema_version": AUDIT_SCHEMA,
                "state": "confirmed",
                "binding": binding,
                "checked_at": now,
                "refresh_at": now + REFRESH,
                "expires_at": now + TTL,
                "observed_at": observed,
                "apps": apps,
            }
            validate_audit(data)
            _save(store, lock, previous, data)
    return data


def invalidate(*, now=None):
    with trusted():
        store = Store(AUDIT_SERVICE)
        with store.locked() as lock:
            raw, previous = raw_snapshot(store)
            now = int(time.time()) if now is None else int(now)
            old = decode_old(raw, validate_audit)
            observed = max(now, _previous_observed(old))
            data = {"schema_version": AUDIT_SCHEMA, "state": "invalidated", "observed_at": observed}
            validate_audit(data)
            _save(store, lock, previous, data)


def require_unrestricted(*, now=None):
    gh_budget.require_restriction(SCOPE, now=now)


def record_restriction(until, *, role, reason, now=None):
    gh_budget.record_restriction(SCOPE, until, role=role, reason=reason, now=now)


def clear_restriction(*, now=None):
    gh_budget.clear_restriction(SCOPE, now=now)
