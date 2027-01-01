"""Общий бюджет запросов GitHub для CLI, таймера, CI и рабочих деревьев."""

import contextlib
from contextvars import ContextVar
import os
from pathlib import Path
import time

from gh_api import RateLimited, TemporaryFailure
import gh_budget_core as core
from local_config import Failure, Store, git


SERVICE = "github-quota"
ANONYMOUS = core.ANONYMOUS
PROBE_LEASE = core.PROBE_LEASE
RESERVE = {"rest": 100, "graphql": 10}
_background = ContextVar("github_background", default=False)


@contextlib.contextmanager
def observation():
    token = _background.set(True)
    try:
        yield
    finally:
        _background.reset(token)


class ObservationDeferred(RateLimited):
    """Резерв ограничивает только фоновые чтения."""


def check_observation(state, scope, role, now, cost=1):
    core.check_time(state, now)
    entry = core.entry_for(state, scope, now)
    remaining = entry["remaining"]
    # После сброса обычный механизм разрешает контрольную пробу.
    if remaining is None or 0 < entry["reset"] <= now or entry["until"] > now:
        return
    free = remaining - sum(row["cost"] for row in entry["reservations"])
    floor = RESERVE[scope.rsplit(":", 1)[-1]]
    if free - cost < floor:
        entry["deferred"] += 1
        core.blocked(entry, scope, reason="reserve", role=role, until=entry["reset"] or now + 60,
                     prefix=f"Фоновое чтение отложено: резерв обязательных проверок ({floor})")


def trusted_root():
    result = git("rev-parse", "--path-format=absolute", "--git-common-dir")
    if result.returncode:
        raise Failure("Не удалось определить доверенную копию Git.")
    try:
        common = Path(result.stdout.decode("utf-8").strip())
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


class Reservation:
    def __init__(self, data, role=None):
        self.data = data
        self.id = data["id"]
        self.scope = data["scope"]
        self.cost = data["cost"]
        self.probe = data["probe"]
        self.epoch = data["epoch"]
        self.role = role
        self.sent = False
        self.completed = False


def _blocked(exc):
    if exc.reason == "reserve":
        error = ObservationDeferred(str(exc), exc.until)
    elif exc.temporary:
        error = TemporaryFailure(str(exc), exc.until)
    else:
        error = RateLimited(str(exc), exc.until)
    error.role = exc.role
    raise error


def _copy(data):
    return {**data, "scopes": {scope: {**entry, "probe": dict(entry["probe"]) if entry["probe"] else None,
                                      "reservations": [dict(row) for row in entry["reservations"]]}
                              for scope, entry in data["scopes"].items()}}


class Budget:
    def __init__(self, service=SERVICE):
        self.store = Store(service)

    def _save(self, lock, previous, state):
        with self.store.stage(state, previous, lock) as staged:
            staged.install()
        os.fsync(lock[0])

    def _load(self, lock, now, *, create=False):
        data, previous = self.store.snapshot()
        if data is None:
            if not create:
                return None, None, None
            state = core.new_state(now)
        else:
            state = core.migrate(data, now)
        return state, previous, data is None

    def reserve(self, scope, *, role=None, now=None, probe_lease=PROBE_LEASE, cost=1):
        with trusted(), self.store.locked() as lock:
            now = int(time.time()) if now is None else int(now)
            state, previous, _ = self._load(lock, now, create=True)
            try:
                if _background.get() and scope != ANONYMOUS:
                    check_observation(state, scope, role, now, cost)
                reservation = core.reserve(state, scope, now, role, probe_lease=probe_lease, cost=cost)
            except core.BudgetBlocked as exc:
                try:
                    self._save(lock, previous, state)
                except Failure:
                    pass
                _blocked(exc)
            except core.BudgetError as exc:
                raise Failure(str(exc)) from None
            self._save(lock, previous, state)
            return Reservation(reservation, role)

    def complete(self, reservation, outcome, now=None):
        if not isinstance(reservation, Reservation) or reservation.completed:
            return None
        with trusted(), self.store.locked() as lock:
            now = int(time.time()) if now is None else int(now)
            state, previous, _ = self._load(lock, now, create=True)
            payload = dict(outcome)
            if payload.get("role") is None:
                payload["role"] = reservation.role
            try:
                entry = core.complete(state, reservation.data, payload, now)
            except core.BudgetError as exc:
                raise Failure(str(exc)) from None
            self._save(lock, previous, state)
            reservation.completed = True
            result = dict(entry)
            result["reservations"] = [dict(row) for row in entry["reservations"]]
            return result

    def release(self, reservation, now=None):
        if not isinstance(reservation, Reservation) or reservation.completed or reservation.sent:
            return
        with trusted(), self.store.locked() as lock:
            now = int(time.time()) if now is None else int(now)
            state, previous, _ = self._load(lock, now)
            if state is None:
                return
            try:
                changed = core.release(state, reservation.data, now)
            except core.BudgetError as exc:
                raise Failure(str(exc)) from None
            if changed:
                self._save(lock, previous, state)
            reservation.completed = True

    def _state(self, now=None):
        with trusted():
            data, _ = self.store.snapshot()
            now = int(time.time()) if now is None else int(now)
            if data is None:
                state = core.new_state(now)
            else:
                try:
                    state = core.migrate(data, now)
                except core.BudgetError as exc:
                    raise Failure(str(exc)) from None
            if now < state["observed_at"]:
                raise Failure("Часы рабочего места откатились. Работа с бюджетом GitHub остановлена.")
        return state, now

    def snapshot(self, now=None):
        state, _ = self._state(now)
        return _copy(state)

    def record_restriction(self, scope, until, *, role=None, reason="rate-limited", now=None):
        with trusted(), self.store.locked() as lock:
            now = int(time.time()) if now is None else int(now)
            state, previous, _ = self._load(lock, now, create=True)
            try:
                core.record_restriction(state, scope, until, role, reason, now)
            except core.BudgetError as exc:
                raise Failure(str(exc)) from None
            self._save(lock, previous, state)

    def describe(self, now=None):
        state, current = self._state(now)
        try:
            return core.describe(state, current)
        except core.BudgetError as exc:
            raise Failure(str(exc)) from None


def require_restriction(scope, *, now=None):
    with trusted():
        data, _ = Store(SERVICE).snapshot()
        if data is None:
            return
        now = int(time.time()) if now is None else int(now)
        try:
            state = core.migrate(data, now)
            core.require_restricted(state, scope, now)
        except core.BudgetBlocked as exc:
            _blocked(exc)
        except core.BudgetError as exc:
            raise Failure(str(exc)) from None


def record_restriction(scope, until, *, role, reason, now=None):
    budget = Budget()
    with trusted(), budget.store.locked() as lock:
        now = int(time.time()) if now is None else int(now)
        state, previous, _ = budget._load(lock, now, create=True)
        try:
            core.record_restriction(state, scope, until, role, reason, now)
        except core.BudgetError as exc:
            raise Failure(str(exc)) from None
        budget._save(lock, previous, state)


def clear_restriction(scope, *, now=None):
    budget = Budget()
    with trusted(), budget.store.locked() as lock:
        now = int(time.time()) if now is None else int(now)
        state, previous, created = budget._load(lock, now)
        if state is None:
            return
        try:
            changed = core.clear_restriction(state, scope, now)
        except core.BudgetError as exc:
            raise Failure(str(exc)) from None
        if changed or not created:
            budget._save(lock, previous, state)


def app_scope(app_id, resource="rest"):
    return core.app_scope(app_id, resource)


def installation_scope(installation_id, resource="rest"):
    return core.installation_scope(installation_id, resource)


def scope_for_path(base, path):
    return core.scope_for_path(base, path)


def describe(now=None):
    return Budget().describe(now)


def snapshot(now=None):
    return Budget().snapshot(now)
