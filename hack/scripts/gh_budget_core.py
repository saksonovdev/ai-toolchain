"""Чистые операции общего бюджета GitHub без сети, файлов и ключей.

Модуль использует только стандартную библиотеку: его исходный текст
встраивается в действие таймера, которое проверяет main до запуска кода
рабочей копии. Формат состояния общий с gh_budget.py.
"""

from email.utils import parsedate_to_datetime
import os
import re
import time


ANONYMOUS = "anonymous:api.github.com"
ROLES = ("develop", "code-review")
REASONS = ("rate-limited", "remaining-zero", "temporary")
KINDS = ("success", "denied", "rate_limited", "temporary")
RESOURCES = ("rest", "graphql")
SCHEMA = 2
PROBE_LEASE = 120
RATE_LIMIT_DELAYS = (60, 120, 240, 480, 960, 1920)
TEMPORARY_DELAYS = (900, 1800, 3600)
SCOPE = re.compile(r"(?:anonymous:api\.github\.com|(?:app|installation):[1-9][0-9]{0,18}:(?:rest|graphql))")
HEX32 = re.compile(r"[0-9a-f]{32}")
ENTRY_KEYS = {"until", "role", "reason", "reset", "remaining", "limit", "source",
              "sent", "deferred", "epoch", "errors", "probe", "reservations", "updated_at"}
RESERVATION_KEYS = {"id", "cost", "at", "probe", "epoch"}
PROBE_KEYS = {"id", "until"}
OLD_ENTRY_KEYS = {"until", "role", "reason"}


class BudgetError(Exception):
    """Повреждённая запись или откат часов."""


class BudgetBlocked(Exception):
    """Локальный отказ до сети с известным сроком следующей проверки."""

    def __init__(self, message, *, until, role, temporary, reason, scope):
        super().__init__(message)
        self.until = until
        self.role = role
        self.temporary = temporary
        self.reason = reason
        self.scope = scope


def utc(until):
    return time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(until))


def positive(value):
    return type(value) is int and 0 < value < 2**63


def nonnegative(value):
    return type(value) is int and 0 <= value < 2**63


def app_scope(app_id, resource="rest"):
    if not positive(int(app_id)) or resource not in RESOURCES:
        raise BudgetError("Проверьте область бюджета GitHub.")
    return f"app:{int(app_id)}:{resource}"


def installation_scope(installation_id, resource="rest"):
    if not positive(int(installation_id)) or resource not in RESOURCES:
        raise BudgetError("Проверьте область бюджета GitHub.")
    return f"installation:{int(installation_id)}:{resource}"


def scope_for_path(base, path):
    if not isinstance(base, str) or not re.fullmatch(r"(?:app|installation):[1-9][0-9]{0,18}", base):
        raise BudgetError("Проверьте область бюджета GitHub.")
    resource = "graphql" if path.partition("?")[0] == "/graphql" else "rest"
    return f"{base}:{resource}"


def default_entry(now):
    return {
        "until": 0, "role": None, "reason": None, "reset": 0,
        "remaining": None, "limit": None, "source": "none",
        "sent": 0, "deferred": 0, "epoch": 0, "errors": 0,
        "probe": None, "reservations": [], "updated_at": now,
    }


def valid_entry(entry):
    if not isinstance(entry, dict) or set(entry) != ENTRY_KEYS:
        return False
    if (not nonnegative(entry.get("until")) or not nonnegative(entry.get("reset"))
            or not (entry.get("role") is None or entry.get("role") in ROLES)
            or not (entry.get("reason") is None or entry.get("reason") in REASONS)
            or not (entry.get("remaining") is None or nonnegative(entry.get("remaining")))
            or not (entry.get("limit") is None or positive(entry.get("limit")))
            or entry.get("source") not in ("header", "audit", "local", "none")
            or not nonnegative(entry.get("sent")) or not nonnegative(entry.get("deferred"))
            or not nonnegative(entry.get("epoch")) or not nonnegative(entry.get("errors"))
            or not nonnegative(entry.get("updated_at"))
            or (entry.get("until") and entry.get("reason") is None)
            or (entry.get("reason") and not entry.get("until"))):
        return False
    probe = entry.get("probe")
    if probe is not None and (
            not isinstance(probe, dict) or set(probe) != PROBE_KEYS
            or not isinstance(probe.get("id"), str) or not HEX32.fullmatch(probe["id"])
            or not positive(probe.get("until"))):
        return False
    reservations = entry.get("reservations")
    if not isinstance(reservations, list) or len(reservations) > 1000:
        return False
    ids = set()
    for row in reservations:
        if (not isinstance(row, dict) or set(row) != RESERVATION_KEYS
                or not isinstance(row.get("id"), str) or not HEX32.fullmatch(row["id"])
                or row["id"] in ids or row.get("cost") not in (1, 2, 5, 10)
                or not nonnegative(row.get("at"))
                or type(row.get("probe")) is not bool
                or not nonnegative(row.get("epoch"))):
            return False
        ids.add(row["id"])
    if probe is not None and probe.get("id") not in ids:
        return False
    return True


def validate_state(data):
    if (not isinstance(data, dict) or set(data) != {"schema_version", "observed_at", "scopes"}
            or type(data.get("schema_version")) is not int or data["schema_version"] != SCHEMA
            or not nonnegative(data.get("observed_at")) or not isinstance(data.get("scopes"), dict)):
        raise BudgetError("Проверьте запись бюджета запросов GitHub.")
    for scope, entry in data["scopes"].items():
        if not isinstance(scope, str) or not SCOPE.fullmatch(scope) or not valid_entry(entry):
            raise BudgetError("Проверьте запись бюджета запросов GitHub.")
    return data


def migrate(data, now):
    """Принимает прежнюю схему B1 и возвращает проверенное состояние схемы 2."""
    if isinstance(data, dict) and data.get("schema_version") == 1:
        message = "Проверьте запись ограничения квоты GitHub."
        if (set(data) != {"schema_version", "observed_at", "scopes"}
                or not nonnegative(data.get("observed_at")) or not isinstance(data.get("scopes"), dict)):
            raise BudgetError(message)
        scopes = {}
        for scope, entry in data["scopes"].items():
            if (not isinstance(scope, str) or not SCOPE.fullmatch(scope) or not isinstance(entry, dict)
                    or set(entry) != OLD_ENTRY_KEYS or not nonnegative(entry.get("until"))
                    or not (entry.get("role") is None or entry.get("role") in ROLES)
                    or entry.get("reason") not in REASONS):
                raise BudgetError(message)
            fresh = default_entry(data["observed_at"])
            fresh.update(until=entry["until"], role=entry["role"], reason=entry["reason"],
                         source="audit" if entry["reason"] else "none")
            scopes[scope] = fresh
        return {"schema_version": SCHEMA, "observed_at": data["observed_at"], "scopes": scopes}
    return validate_state(data)


def new_state(now):
    return {"schema_version": SCHEMA, "observed_at": now, "scopes": {}}


def check_time(state, now):
    if not nonnegative(now):
        raise BudgetError("Проверьте время рабочего места.")
    if now < state["observed_at"]:
        raise BudgetError("Часы рабочего места откатились. Работа с бюджетом GitHub остановлена.")
    state["observed_at"] = now


def entry_for(state, scope, now):
    if not isinstance(scope, str) or not SCOPE.fullmatch(scope):
        raise BudgetError("Проверьте область бюджета GitHub.")
    entry = state["scopes"].setdefault(scope, default_entry(now))
    return entry


def merge_restriction(entry, until, role, reason):
    if not positive(until) or reason not in REASONS:
        raise BudgetError("Проверьте ограничение бюджета GitHub.")
    current = entry["until"]
    if current > until:
        return
    if current == until and entry["reason"] == "temporary" and reason != "temporary":
        return
    if current == until and entry["reason"] == reason and entry["role"] == role:
        return
    entry.update(until=until, role=role if role is not None else entry["role"], reason=reason)
    entry["epoch"] += 1


def message(entry, scope, *, role, until, prefix="Достигнут лимит запросов GitHub"):
    text = prefix
    if role:
        text += f" (роль {role})"
    remaining = entry.get("remaining")
    text += f". Остаток: {remaining if remaining is not None else 'неизвестен'}"
    source = entry.get("source", "none")
    text += f" (источник: {source})"
    return f"{text}. Следующая проверка после {utc(until)}. Область: {scope}."


def blocked(entry, scope, *, reason, role, until, temporary=False, prefix=None):
    if prefix is None:
        if temporary:
            prefix = "GitHub временно недоступен"
        else:
            prefix = "Достигнут лимит запросов GitHub"
    raise BudgetBlocked(message(entry, scope, role=role or entry.get("role"), until=until, prefix=prefix),
                        until=until, role=role or entry.get("role"), temporary=temporary,
                        reason=reason, scope=scope)


def require_restricted(state, scope, now, *, role=None):
    check_time(state, now)
    if not isinstance(scope, str) or not SCOPE.fullmatch(scope):
        raise BudgetError("Проверьте область бюджета GitHub.")
    entry = state["scopes"].get(scope)
    if not entry or entry["until"] <= now:
        return
    reason = entry["reason"]
    temporary = reason == "temporary"
    blocked(entry, scope, reason=reason, role=role, until=entry["until"], temporary=temporary)


def _prune_stale_probe(entry, now):
    probe = entry.get("probe")
    if not probe or probe["until"] > now:
        return False
    reservation_id = probe["id"]
    remaining = entry.get("reservations", [])
    found = next((row for row in remaining if row["id"] == reservation_id), None)
    if found is not None:
        # Сомнительная стоимость не возвращается: уменьшаем известный остаток.
        if entry["remaining"] is not None:
            entry["remaining"] = max(0, entry["remaining"] - found["cost"])
        entry["reservations"] = [row for row in remaining if row["id"] != reservation_id]
    entry["probe"] = None
    return True


def reserve(state, scope, now, role=None, *, probe_lease=PROBE_LEASE, cost=1):
    check_time(state, now)
    entry = entry_for(state, scope, now)
    entry["updated_at"] = now
    stored_role = entry.get("role") or role
    if entry["until"] > now:
        entry["deferred"] += 1
        reason = entry["reason"]
        blocked(entry, scope, reason=reason, role=stored_role, until=entry["until"],
                temporary=reason == "temporary")
    changed = _prune_stale_probe(entry, now)
    if entry["probe"] is not None and entry["probe"]["until"] > now:
        entry["deferred"] += 1
        blocked(entry, scope, reason="temporary", role=stored_role, until=entry["probe"]["until"],
                temporary=True, prefix="Контрольная проба GitHub уже выполняется")
    expired = entry["until"] > 0 and entry["until"] <= now
    if expired and entry["probe"] is None:
        probe_id = os.urandom(16).hex()
        entry["probe"] = {"id": probe_id, "until": now + probe_lease}
    else:
        probe_id = None
    if not expired and entry["remaining"] is not None:
        reserved = sum(row["cost"] for row in entry["reservations"])
        if entry["remaining"] - reserved < cost:
            until = entry["reset"] if entry["reset"] > now else now + 60
            merge_restriction(entry, until, stored_role, "remaining-zero")
            entry["deferred"] += 1
            blocked(entry, scope, reason="remaining-zero", role=stored_role, until=until,
                    prefix="Остаток бюджета GitHub исчерпан")
    reservation_id = probe_id or os.urandom(16).hex()
    reservation = {"id": reservation_id, "cost": cost, "at": now,
                   "probe": bool(probe_id), "epoch": entry["epoch"]}
    entry["reservations"].append(reservation)
    return dict(reservation, scope=scope, role=role)


def _meta(outcome):
    values = {}
    remaining = outcome.get("remaining")
    limit = outcome.get("limit")
    reset = outcome.get("reset")
    values["remaining"] = remaining if nonnegative(remaining) else None
    values["limit"] = limit if positive(limit) else None
    values["reset"] = reset if nonnegative(reset) else None
    return values


def _apply_headers(entry, meta, stale, now, cost):
    if stale:
        return
    # Порядок прихода ответов не определяет порядок расхода квоты.
    # Больший остаток подтверждает только следующее окно.
    if (entry["remaining"] is not None and entry["reset"] > now
            and meta["reset"] in (None, entry["reset"])):
        if meta["remaining"] is None:
            entry["remaining"] = max(0, entry["remaining"] - cost)
            entry["source"] = "local"
            return
        meta["remaining"] = min(entry["remaining"], meta["remaining"])
    if meta["remaining"] is None and meta["reset"] is None:
        entry.update(remaining=None, limit=None, reset=0, source="none")
        return
    if meta["reset"] is not None and meta["reset"] >= entry["reset"]:
        entry["reset"] = meta["reset"]
    elif meta["reset"] is not None and meta["reset"] < entry["reset"]:
        return
    if meta["remaining"] is not None:
        entry["remaining"] = meta["remaining"]
    elif meta["reset"] is not None:
        entry["remaining"] = None
    if meta["limit"] is not None:
        entry["limit"] = meta["limit"]
    elif meta["reset"] is not None:
        entry["limit"] = None
    entry["source"] = "header"


def complete(state, reservation, outcome, now):
    check_time(state, now)
    scope = reservation["scope"]
    role = outcome.get("role")
    kind = outcome.get("kind")
    if kind not in KINDS:
        raise BudgetError("Проверьте результат запроса к GitHub.")
    entry = entry_for(state, scope, now)
    reservations = entry["reservations"]
    found = next((row for row in reservations if row["id"] == reservation["id"]), None)
    if found is not None:
        reservations.remove(found)
    if entry["probe"] and entry["probe"]["id"] == reservation["id"]:
        entry["probe"] = None
    entry["sent"] += 1
    entry["updated_at"] = now
    meta = _meta(outcome)
    stale = meta["reset"] is not None and entry["reset"] > 0 and meta["reset"] < entry["reset"]
    same_window = not stale and entry["epoch"] == reservation.get("epoch")
    _apply_headers(entry, meta, stale, now, reservation["cost"])
    if kind == "success":
        if entry["until"] > 0 and same_window and (
                entry["until"] <= now or reservation.get("probe")):
            entry.update(until=0, role=role or entry["role"], reason=None, errors=0)
            entry["epoch"] += 1
        if same_window and not stale and entry["remaining"] == 0:
            until = entry["reset"] if entry["reset"] > now else now + 60
            merge_restriction(entry, until, role, "remaining-zero")
        return entry
    if kind == "rate_limited":
        deadline = outcome.get("until") if positive(outcome.get("until")) else 0
        if deadline <= now:
            index = min(entry["errors"], len(RATE_LIMIT_DELAYS) - 1)
            deadline = now + RATE_LIMIT_DELAYS[index]
        entry["errors"] += 1
        merge_restriction(entry, deadline, role, "rate-limited")
        return entry
    if kind == "temporary":
        deadline = outcome.get("until") if positive(outcome.get("until")) else 0
        if deadline <= now:
            index = min(entry["errors"], len(TEMPORARY_DELAYS) - 1)
            deadline = max(deadline, now + TEMPORARY_DELAYS[index])
        entry["errors"] += 1
        merge_restriction(entry, deadline, role, "temporary")
        return entry
    # Обычный отказ в доступе не назначает ожидание квоты.
    return entry


def release(state, reservation, now):
    check_time(state, now)
    scope = reservation["scope"]
    entry = state["scopes"].get(scope)
    if entry is None:
        return False
    before = len(entry["reservations"])
    entry["reservations"] = [row for row in entry["reservations"] if row["id"] != reservation["id"]]
    changed = len(entry["reservations"]) != before
    if entry["probe"] and entry["probe"]["id"] == reservation["id"]:
        entry["probe"] = None
        changed = True
    if changed:
        entry["updated_at"] = now
    return changed


def record_restriction(state, scope, until, role, reason, now):
    check_time(state, now)
    if not positive(until) or role not in (None, *ROLES) or reason not in REASONS:
        raise BudgetError("Проверьте параметры ограничения квоты GitHub.")
    entry = entry_for(state, scope, now)
    entry["updated_at"] = now
    merge_restriction(entry, until, role, reason)


def clear_restriction(state, scope, now):
    check_time(state, now)
    entry = state["scopes"].get(scope)
    if entry is None:
        return False
    if not entry["reservations"] and entry["remaining"] is None and entry["reset"] == 0:
        del state["scopes"][scope]
        return True
    entry.update(until=0, role=None, reason=None, probe=None, errors=0)
    entry["epoch"] += 1
    entry["updated_at"] = now
    return True


def scope_status(entry, now):
    remaining = entry.get("remaining")
    return {
        "remaining": remaining,
        "remaining_known": remaining is not None,
        "source": entry.get("source", "none"),
        "limit": entry.get("limit"),
        "reset": entry.get("reset", 0),
        "until": entry.get("until", 0),
        "reason": entry.get("reason"),
        "role": entry.get("role"),
        "sent": entry.get("sent", 0),
        "deferred": entry.get("deferred", 0),
        "probe_until": (entry.get("probe") or {}).get("until", 0),
        "reserved": sum(row["cost"] for row in entry.get("reservations", [])),
        "next_check_at": max(entry.get("until", 0), (entry.get("probe") or {}).get("until", 0)) if (
            entry.get("until", 0) > now or (entry.get("probe") or {}).get("until", 0) > now) else 0,
    }


def describe(state, now, prefix="Квота GitHub"):
    check_time(state, now)
    lines = []
    for scope in sorted(state["scopes"]):
        info = scope_status(state["scopes"][scope], now)
        remaining = info["remaining"] if info["remaining_known"] else "неизвестен"
        line = (f"{prefix} {scope}: остаток {remaining}, источник {info['source']}, "
                f"отправок {info['sent']}, пропусков {info['deferred']}")
        if info["limit"] is not None:
            line += f", лимит {info['limit']}"
        if info["reset"]:
            line += f", сброс {utc(info['reset'])}"
        if info["until"]:
            line += f", ожидание до {utc(info['until'])}"
        if info["probe_until"] and info["probe_until"] > now:
            line += f", проба до {utc(info['probe_until'])}"
        lines.append(line)
    if not lines:
        lines.append(f"{prefix}: данных о расходе нет.")
    return lines


def parse_retry_after(value, now):
    if isinstance(value, str):
        if re.fullmatch(r"[0-9]{1,10}", value):
            return now + int(value)
        try:
            date = parsedate_to_datetime(value)
            if date.tzinfo:
                return max(0, int(date.timestamp()))
        except (ValueError, TypeError, OverflowError, OSError):
            pass
    return None


def parse_meta(headers, status, now):
    """Берёт только числовые заголовки квоты и срок; тела и адреса не сохраняет."""
    def header(name):
        try:
            value = headers.get(name)
        except AttributeError:
            return None
        return value if isinstance(value, str) else None

    remaining = header("X-RateLimit-Remaining")
    reset = header("X-RateLimit-Reset")
    limit = header("X-RateLimit-Limit")
    retry = header("Retry-After")
    meta = {
        "status": status,
        "remaining": int(remaining) if remaining and re.fullmatch(r"[0-9]{1,10}", remaining) else None,
        "reset": int(reset) if reset and re.fullmatch(r"[0-9]{1,10}", reset) else None,
        "limit": int(limit) if limit and re.fullmatch(r"[0-9]{1,10}", limit) else None,
        "retry_after": retry,
        "until": 0,
    }
    retry_after = parse_retry_after(retry, now)
    deadline = retry_after or 0
    if meta["remaining"] == 0 and meta["reset"] is not None:
        deadline = max(deadline, meta["reset"])
    meta["until"] = deadline
    return meta


def classify(status, expected, meta, now=None):
    """Возвращает класс ответа для бюджета и признак лимита."""
    if status == expected:
        return "success", False
    now = int(time.time()) if now is None else now
    retry = meta.get("retry_after")
    exhausted = meta.get("remaining") == 0
    delay = parse_retry_after(retry, now)
    limited = status == 429 or (status == 403 and (exhausted or delay is not None))
    if limited:
        return "rate_limited", True
    if 500 <= status < 600:
        return "temporary", False
    return "denied", False
