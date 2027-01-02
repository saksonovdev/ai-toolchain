"""Событийное пробуждение Scheduler и расчёт срока следующей сверки.

Сигналы носят только характер подсказки: они не дают допуска, не
подтверждают результат операции и не запускают слияние. Доверенный
CLI записывает их в локальный журнал, а штатная сверка заново читает
GitHub, журналы и допуски. При недоступности OpenCode или потере сигнала
остаётся резервный таймер на 15 минут.
"""

from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import re
import stat
import subprocess
import time

from local_config import Failure, Store


ROOT = Path(__file__).resolve().parents[2]


REPO_ID = 1483171763
SERVICE = "github-scheduling"
SCHEMA = 1
FALLBACK_INTERVAL = 15 * 60
CI_INTERVAL = 2 * 60
PROVIDER_DELAYS = (120, 240, 480, 900)
IMMEDIATE_DELAY = 1
MAX_EVENTS = 200
KIND = re.compile(r"[a-z][a-z0-9_-]{1,40}")
SOURCE = re.compile(r"[a-z][a-z0-9_-]{1,32}")
HEX40 = re.compile(r"[0-9a-f]{40}")
TIMER_ID = re.compile(r"aut_[A-Za-z0-9]+")
EVENT_KEYS = {"seq", "key", "kinds", "at", "issue", "pr", "sha", "source"}
STATE_KEYS = {"schema", "repo_id", "seq", "processed", "finished_seq", "events",
              "provider_failures", "last_wake", "next_check", "run_requested"}


def require(condition, message="Сверьте журнал событий Scheduler."):
    if not condition:
        raise Failure(message)


def positive(value):
    return type(value) is int and 0 < value < 2 ** 63


def nonnegative(value):
    return type(value) is int and 0 <= value < 2 ** 63


def empty_state():
    return {
        "schema": SCHEMA,
        "repo_id": REPO_ID,
        "seq": 0,
        "processed": 0,
        "finished_seq": 0,
        "events": [],
        "provider_failures": 0,
        "last_wake": None,
        "next_check": None,
        "run_requested": 0,
    }


def validate_event(row):
    require(isinstance(row, dict) and set(row) == EVENT_KEYS
            and nonnegative(row["seq"]) and isinstance(row["key"], str)
            and 1 <= len(row["key"]) <= 80
            and isinstance(row["kinds"], list) and 1 <= len(row["kinds"]) <= 16
            and all(isinstance(k, str) and KIND.fullmatch(k) for k in row["kinds"])
            and len(set(row["kinds"])) == len(row["kinds"])
            and nonnegative(row["at"])
            and (row["issue"] is None or positive(row["issue"]))
            and (row["pr"] is None or positive(row["pr"]))
            and (row["sha"] is None or isinstance(row["sha"], str) and HEX40.fullmatch(row["sha"]))
            and isinstance(row["source"], str) and SOURCE.fullmatch(row["source"]),
            "Повреждён журнал событий Scheduler.")


def validate_state(state):
    require(isinstance(state, dict) and set(state) == STATE_KEYS
            and state["schema"] == SCHEMA and state["repo_id"] == REPO_ID
            and nonnegative(state["seq"]) and nonnegative(state["processed"])
            and nonnegative(state["finished_seq"]) and state["processed"] <= state["seq"]
            and state["finished_seq"] <= state["seq"]
            and isinstance(state["events"], list) and len(state["events"]) <= MAX_EVENTS
            and nonnegative(state["provider_failures"])
            and nonnegative(state["run_requested"]) and state["run_requested"] <= state["seq"],
            "Повреждён журнал событий Scheduler.")
    seen = set()
    for row in state["events"]:
        validate_event(row)
        require(row["seq"] > state["processed"] and row["key"] not in seen
                and row["seq"] <= state["seq"],
                "Повреждён журнал событий Scheduler.")
        seen.add(row["key"])
    if state["next_check"] is not None:
        item = state["next_check"]
        require(isinstance(item, dict) and set(item) == {"at", "reason", "source"}
                and positive(item["at"]) and isinstance(item["reason"], str)
                and KIND.fullmatch(item["reason"])
                and item["source"] in ("wake", "fallback"),
                "Повреждён срок следующей сверки Scheduler.")
    if state["last_wake"] is not None:
        item = state["last_wake"]
        require(isinstance(item, dict)
                and set(item) == {"at", "reason", "detail", "seq", "kinds"}
                and nonnegative(item["at"]) and isinstance(item["reason"], str)
                and item["reason"] in ("event", "due", "fallback")
                and (item["detail"] is None or isinstance(item["detail"], str))
                and nonnegative(item["seq"]) and isinstance(item["kinds"], list)
                and all(isinstance(k, str) and KIND.fullmatch(k) for k in item["kinds"]),
                "Повреждён журнал событий Scheduler.")
    return state


def load_state(root=None):
    with trusted(root):
        store = Store(SERVICE)
        state, _ = store.snapshot()
    if state is None:
        return empty_state()
    return validate_state(state)


def _save(store, lock, previous, state):
    validate_state(state)
    with store.stage(state, previous, lock) as staged:
        staged.install()
    with _errors():
        os.fsync(lock[0])


@contextmanager
def _errors():
    try:
        yield
    except OSError:
        raise Failure("Не удалось сохранить локальный журнал событий Scheduler.") from None


def _with_store(mutate, *, root=None, retries=20, pause=0.05):
    """Короткая запись журнала; при занятости ждёт завершения чтения/записи."""
    with trusted(root):
        store = Store(SERVICE)
        for attempt in range(retries + 1):
            try:
                with store.locked() as lock:
                    state, previous = store.snapshot()
                    if state is None:
                        state = empty_state()
                    else:
                        validate_state(state)
                    result = mutate(state)
                    if result is not False:
                        _save(store, lock, previous, state)
                    return result is not False and result
            except Failure as exc:
                if "занято" not in str(exc) or attempt == retries:
                    raise
                time.sleep(pause)


@contextmanager
def trusted(root=None):
    """Журнал событий хранится в доверенной основной копии проекта."""
    target = Path(ROOT if root is None else root)
    previous = Path.cwd()
    if previous != target:
        os.chdir(target)
    try:
        yield
    finally:
        if Path.cwd() != previous:
            os.chdir(previous)


def _key(issue, pr, sha):
    if issue is not None:
        return f"issue:{issue}"
    if pr is not None:
        return f"pr:{pr}"
    if sha is not None:
        return f"sha:{sha[:12]}"
    return "repo"


def _validate_emit(kind, issue, pr, sha, source):
    require(isinstance(kind, str) and KIND.fullmatch(kind), "Проверьте тип события Scheduler.")
    require(isinstance(source, str) and SOURCE.fullmatch(source), "Проверьте источник события Scheduler.")
    require(issue is None or positive(issue), "Проверьте номер задачи в событии Scheduler.")
    require(pr is None or positive(pr), "Проверьте номер PR в событии Scheduler.")
    require(sha is None or isinstance(sha, str) and HEX40.fullmatch(sha),
            "Проверьте SHA в событии Scheduler.")


SIGNAL_COMMANDS = {
    "review": "review-published",
    "merge": "merge-confirmed",
    "pr": "pr-published",
    "push": "push",
    "request-review": "request-review",
    "issue-resolve-thread": "thread-resolved",
    "assign": "issue-assigned",
}


def signal_command(command, data):
    """Безопасно извлекает поля сигнала из успешной команды GitHub CLI."""
    kind = SIGNAL_COMMANDS.get(command)
    if kind is None or not isinstance(data, dict):
        return None
    issue = data.get("issue")
    pr = data.get("pr")
    sha = data.get("sha")
    fields = {
        "issue": issue if positive(issue) else None,
        "pr": pr if positive(pr) else None,
        "sha": sha if isinstance(sha, str) and HEX40.fullmatch(sha) else None,
        "source": "cli",
    }
    return kind, fields


def emit(kind, *, issue=None, pr=None, sha=None, source="cli", now=None, run=True,
         root=None):
    """Сохраняет сигнал в журнал и по возможности сразу будит существующий таймер."""
    _validate_emit(kind, issue, pr, sha, source)
    now = int(time.time()) if now is None else int(now)
    require(nonnegative(now), "Проверьте время события Scheduler.")
    if not can_wake(workspace_state(root)):
        return None

    def mutate(state):
        seq = state["seq"] + 1
        key = _key(issue, pr, sha)
        row = next((e for e in state["events"] if e["key"] == key), None)
        if row is not None:
            if kind not in row["kinds"]:
                row["kinds"] = sorted([*row["kinds"], kind])
            row["seq"] = seq
            row["at"] = min(row["at"], now)
            row["issue"] = issue if issue is not None else row["issue"]
            row["pr"] = pr if pr is not None else row["pr"]
            row["sha"] = sha if sha is not None else row["sha"]
            row["source"] = source
        else:
            if len(state["events"]) >= MAX_EVENTS:
                # Ограничиваем журнал, сохраняя самые свежие ожидающие сигналы.
                state["events"] = sorted(state["events"], key=lambda e: e["seq"])[1:]
            state["events"].append({
                "seq": seq, "key": key, "kinds": [kind], "at": now,
                "issue": issue, "pr": pr, "sha": sha, "source": source,
            })
        state["seq"] = seq
        return seq

    seq = _with_store(mutate, root=root)
    if run:
        trigger_now(seq, root=root)
    return seq


def emit_safe(kind, **kwargs):
    """Сигнал не должен превращать успешную внешнюю запись в неопределённый отказ."""
    try:
        return emit(kind, **kwargs)
    except (Failure, OSError, ValueError, TypeError):
        return None


def _lock_file(service, root=None):
    base = Path(ROOT if root is None else root)
    return base / ".local/config" / service / "manifest.json.lock"


def busy(service, root=None):
    path = _lock_file(service, root)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            return True
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        except OSError:
            return True
        finally:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
        return False
    finally:
        os.close(fd)


def workspace_state(root=None):
    try:
        with trusted(root):
            state, _ = Store("workspace").snapshot()
    except Failure:
        return None
    return state if isinstance(state, dict) else None


def can_wake(state):
    return (isinstance(state, dict) and state.get("enabled") is True
            and isinstance(state.get("timer"), str) and TIMER_ID.fullmatch(state["timer"]))


def run_automation(timer_id):
    require(isinstance(timer_id, str) and TIMER_ID.fullmatch(timer_id),
            "Проверьте идентификатор таймера Scheduler.")
    command = ["opencode", "api", "post", f"/api/experimental/automation/{timer_id}/run"]
    try:
        result = subprocess.run(command, capture_output=True, timeout=15, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        raise Failure("Не удалось разбудить Scheduler через OpenCode.") from None
    require(result.returncode == 0, "Не удалось разбудить Scheduler через OpenCode.")


def trigger_now(seq, *, kernel=None, root=None):
    """Запускает существующий резервный таймер сейчас, не меняя его расписание."""
    if any(busy(service, root) for service in
           ("workspace", "github-dispatch", "github-dispatch-maintenance")):
        return False
    state = workspace_state(root)
    if not can_wake(state):
        return False

    def mark(current):
        if not current["events"] or max(e["seq"] for e in current["events"]) < seq:
            return False
        if current["run_requested"] > current["processed"]:
            return False
        current["run_requested"] = seq
        return True

    def release(current):
        if current["run_requested"] <= current["processed"]:
            return False
        # Неудачный вызов OpenCode не оставляет ложную заявку навсегда.
        current["run_requested"] = 0
        return True

    try:
        if not _with_store(mark, root=root):
            return False
        try:
            (kernel or run_automation)(state["timer"])
        except (Failure, OSError):
            _with_store(release, root=root)
            return False
        return True
    except (Failure, OSError):
        return False


def kick(root=None):
    """Закрывает гонку между окончанием такта и сигналом, пришедшим после него."""
    try:
        state = load_state(root)
        if not state["events"]:
            return False
        seq = max(e["seq"] for e in state["events"])
        if seq <= state["processed"] or seq <= state["finished_seq"]:
            return False
        return trigger_now(seq, root=root)
    except (Failure, OSError):
        return False


def begin_tick(now=None, root=None):
    """Фиксирует причину пробуждения и возвращает границу уже поступивших сигналов."""
    now = int(time.time()) if now is None else int(now)
    require(nonnegative(now), "Проверьте время события Scheduler.")

    def mutate(state):
        events = sorted(state["events"], key=lambda e: e["seq"])
        kinds = sorted({kind for e in events for kind in e["kinds"]})
        if events:
            reason, detail = "event", kinds[0] if len(kinds) == 1 else ",".join(kinds)
        elif state["next_check"] and state["next_check"]["at"] <= now + 60:
            reason, detail = "due", state["next_check"]["reason"]
        else:
            reason, detail = "fallback", None
        start = {"at": now, "seq": state["seq"], "reason": reason, "detail": detail,
                 "kinds": kinds}
        state["last_wake"] = {"at": now, "reason": reason, "detail": detail,
                              "seq": state["seq"], "kinds": kinds}
        return start

    return _with_store(mutate, root=root)


def provider_delay(failures):
    require(positive(failures), "Проверьте счётчик недоступности провайдера.")
    return PROVIDER_DELAYS[min(failures, len(PROVIDER_DELAYS)) - 1]


def plan(now, *, result=None, observed=None, waiting_until=None, provider_failures=0):
    """Чистый расчёт срока следующей сверки по фактам такта."""
    require(nonnegative(now) and nonnegative(provider_failures),
            "Проверьте время и счётчик ожидания Scheduler.")
    observed = observed if isinstance(observed, dict) else {}
    candidates = []
    provider = observed.get("provider", {}).get("status") if isinstance(
        observed.get("provider"), dict) else None
    if provider == "unavailable":
        failures = provider_failures + 1
        candidates.append((now + provider_delay(failures), "provider-backoff"))
    else:
        failures = 0
    if waiting_until is not None:
        require(type(waiting_until) in (int, float) and waiting_until >= 0,
                "Проверьте срок ожидания GitHub в Scheduler.")
        candidates.append((max(int(waiting_until), now + 1), "waiting-until"))
    ci = observed.get("ci", {}).get("status") if isinstance(observed.get("ci"), dict) else None
    if result == "waiting-ci" or ci in ("queued", "in-progress"):
        candidates.append((now + CI_INTERVAL, "ci-poll"))
    if result in ("confirmed", "restored"):
        candidates.append((now + IMMEDIATE_DELAY, "followup"))
    if candidates:
        due, reason = min(candidates, key=lambda item: (item[0], item[1]))
    else:
        due, reason = None, None
    return {"due": due, "reason": reason, "provider_failures": failures}


def _reason_slug(value, default):
    value = value if isinstance(value, str) else ""
    value = re.sub(r"[^a-z0-9_-]+", "-", value.lower()).strip("-")
    if not value or not KIND.fullmatch(value):
        value = default
    return value[:40]


def finish_tick(start, plan_data, *, now=None, fallback_next=None,
                extra_candidates=(), root=None):
    """Потребляет сигналы до границы начала такта и сохраняет следующий срок."""
    now = int(time.time()) if now is None else int(now)
    require(nonnegative(now), "Проверьте время события Scheduler.")
    require(isinstance(start, dict) and nonnegative(start.get("seq"))
            and isinstance(plan_data, dict),
            "Повреждено состояние такта Scheduler.")
    provider = plan_data.get("provider_failures", 0)
    require(nonnegative(provider), "Повреждён счётчик ожидания Scheduler.")
    fallback_next = None if fallback_next is None else int(fallback_next)
    require(fallback_next is None or positive(fallback_next),
            "Проверьте срок резервного таймера Scheduler.")
    extra = list(extra_candidates)
    if plan_data.get("due") is not None:
        extra.append((int(plan_data["due"]), _reason_slug(plan_data.get("reason"), "due")))

    def mutate(state):
        bound = min(int(start["seq"]), state["seq"])
        state["events"] = [e for e in state["events"] if e["seq"] > bound]
        state["processed"] = max(state["processed"], bound)
        state["provider_failures"] = provider
        candidates = list(extra)
        if state["events"]:
            candidates.append((now + IMMEDIATE_DELAY, "event-followup"))
        if fallback_next is not None:
            candidates.append((fallback_next, "fallback"))
        waiting = [candidate for candidate in candidates if candidate[1] == "waiting-until"]
        if waiting:
            # Подтверждённый срок GitHub важнее раннего резервного такта:
            # резервный такт до срока не должен отложить сверку ещё на 15 минут.
            due, reason = min(waiting)
            source = "fallback" if fallback_next == due else "wake"
        elif candidates:
            due, reason = min(candidates, key=lambda item: (item[0], item[1]))
            source = "fallback" if reason == "fallback" else "wake"
        else:
            due, reason, source = None, None, None
        next_check = None if due is None else {"at": int(due), "reason": reason, "source": source}
        state["next_check"] = next_check
        state["finished_seq"] = state["seq"]
        return {
            "next_check": next_check,
            "events_remaining": [dict(e) for e in state["events"]],
            "provider_failures": provider,
        }

    return _with_store(mutate, root=root)


def describe(state=None, root=None):
    """Безопасная сводка без секретов и путей для диагностики."""
    try:
        state = load_state(root) if state is None else validate_state(state)
    except Failure:
        return {"last_wake": None, "next_check": None}
    return {"last_wake": state["last_wake"], "next_check": state["next_check"]}
