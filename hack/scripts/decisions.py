"""Обращения агентов к ScheduleAgent при блокировке работы.

Модуль работает только с локальными журналами и OpenCode API. Он не
обращается к GitHub, не использует ключи и не создаёт новые сессии.
Вопрос, решение и доставка сохраняются в доверенной копии через Store.
"""

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import time

import agent_workflows as flow
from local_config import Failure, Store


ROOT = Path(__file__).resolve().parents[2]
TREES = ROOT.parent / "ai-toolchain.worktrees"
REPO_ID = 1483171763
SERVICE = "github-decisions"
SCHEMA = 1
ROUTES = ("primary", "maintenance")
TASK_ROLES = ("develop", "code-review")
MANIFEST_ROLES = {"plan-agent": "PlanAgent", "release-agent": "ReleaseAgent",
                  "spec-agent": "SpecAgent"}
ROLE_NAMES = TASK_ROLES + tuple(MANIFEST_ROLES)
SCHEDULERS = {"primary": "Scheduler", "maintenance": "MaintenanceScheduler"}
DISPLAY = {"Scheduler": "ScheduleAgent · основная очередь",
           "MaintenanceScheduler": "ScheduleAgent · обслуживание",
           "CodeReviewAgent": "ReviewAgent", "SpecAgent": "SpecAgent"}
PREVIOUS_DISPLAY = {"Scheduler": ("SchedulerAgent · основная очередь",),
                    "MaintenanceScheduler": ("SchedulerAgent · обслуживание",)}
TITLES = {role: tuple(dict.fromkeys("ai-toolchain · " + name
                                    for name in (DISPLAY.get(role, role),
                                                 *PREVIOUS_DISPLAY.get(role, ()), role)))
          for role in ("Scheduler", "MaintenanceScheduler", "PlanAgent", "ReleaseAgent",
                       "SpecAgent")}
REVIEW_TITLES = ("ReviewAgent", "ai-toolchain · ReviewAgent", "ai-toolchain · CodeReviewAgent")
KINDS = ("reversible", "reconcile", "escalate")
REASONS = ("scope", "acceptance", "rights", "owner-decision", "irreversible")
DELIVERY = ("prepared", "sending", "sent", "uncertain", "stale")
ACTION_TYPES = ("wait", "verify", "choose", "reorder", "request-recovery")
SECRET = re.compile(
    r"gh[pousr]_[A-Za-z0-9]{10,}|github_pat_[A-Za-z0-9_]{10,}|"
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----|"
    r"(?:token|secret|password)\s*[:=]\s*\S+", re.I)
HEX32 = re.compile(r"[0-9a-f]{32}")
HEX40 = re.compile(r"[0-9a-f]{40}")
HEX64 = re.compile(r"[0-9a-f]{64}")
SESSION = re.compile(r"ses_[A-Za-z0-9]+")
TOKEN = re.compile(r"[a-z][a-z0-9-]{1,63}")
ISO = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
BANNED_KEYS = {"approve", "approve-development", "resume-development", "approvers",
               "paused", "labels", "permissions", "rights", "roles", "timer",
               "schedule", "branch_protection", "admission", "merge", "publish",
               "release", "tag", "announce", "retry", "write", "push", "commit",
               "assign", "review", "pause", "resume"}


def require(condition, message="Сверьте обращение и доверенные данные."):
    if not condition:
        raise Failure(message)


def positive(value):
    return type(value) is int and 0 < value < 2 ** 63


def nonnegative(value):
    return type(value) is int and 0 <= value < 2 ** 63


def _hex(value, pattern):
    return isinstance(value, str) and pattern.fullmatch(value)


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     allow_nan=False).encode("utf-8")).hexdigest()


def _text(value, name, limit=4000):
    require(isinstance(value, str) and 0 < len(value) <= limit and value == value.strip()
            and not any(ord(char) < 32 and char not in "\n\t" for char in value)
            and not SECRET.search(value), f"Проверьте поле {name} обращения.")
    return value


def _token(value, name):
    require(isinstance(value, str) and TOKEN.fullmatch(value), f"Проверьте поле {name}.")
    return value


def _time(value, name):
    if type(value) is int and positive(value):
        return value
    require(isinstance(value, str) and ISO.fullmatch(value),
            f"Проверьте время {name}: нужна дата UTC или Unix-время.")
    try:
        return int(datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
                   .replace(tzinfo=timezone.utc).timestamp())
    except ValueError:
        raise Failure(f"Проверьте время {name}.") from None


def _iso(value):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(value))


def _reject_banned(value, path="decision"):
    if isinstance(value, dict):
        for key, item in value.items():
            require(isinstance(key, str) and key.casefold() not in BANNED_KEYS,
                    f"Решение не может менять допуск, паузу, права, роли, метки или таймер ({path}).")
            _reject_banned(item, path)
    elif isinstance(value, list):
        for item in value:
            _reject_banned(item, path)


def _chdir(path):
    previous = Path.cwd()
    os.chdir(path)
    return previous


@contextmanager
def trusted(root=None):
    target = Path(ROOT if root is None else root)
    previous = _chdir(target)
    try:
        yield target
    finally:
        if Path.cwd() != previous:
            os.chdir(previous)


def _verify_oc_session(oc, session, *, directory, titles):
    require(_hex(session, SESSION), "Проверьте сессию роли.")
    directories = directory if isinstance(directory, (tuple, list, set)) else (directory,)
    directories = {str(item) for item in directories}
    try:
        item = oc("get", "/api/session/" + session)
    except (Failure, OSError, KeyError, TypeError, ValueError):
        raise Failure("Не удалось проверить существующую сессию роли.") from None
    require(isinstance(item, dict) and item.get("id") == session
            and item.get("title") in titles
            and isinstance(item.get("location"), dict)
            and item["location"].get("directory") in directories
            and isinstance(item.get("time"), dict) and not item["time"].get("archived"),
            "Сессия роли не подтверждена или подменена. Сверьте её до обращения.")
    return item


def _workspace(root, oc):
    with trusted(root):
        state, _ = Store("workspace").snapshot()
    require(isinstance(state, dict) and state.get("root") == str(root)
            and state.get("repo_id") == REPO_ID and type(state.get("enabled")) is bool,
            "Проверьте локальный манифест workspace.")
    return state


def _scheduler_session(state, route, root, oc):
    key = SCHEDULERS[route]
    session = state.get(key)
    require(isinstance(session, str), f"Нет проверенной сессии {key} для маршрута {route}.")
    _verify_oc_session(oc, session, directory=root, titles=TITLES[key])
    return session


def _manifest_session(state, role, root, oc):
    key = MANIFEST_ROLES[role]
    session = state.get(key)
    require(isinstance(session, str), f"Сессия роли {role} отсутствует в манифесте workspace.")
    _verify_oc_session(oc, session, directory=root, titles=TITLES[key])
    return session


def _all_manifest_sessions(state):
    return {state[key] for key in ("Scheduler", "MaintenanceScheduler", "PlanAgent",
                                   "ReleaseAgent", "SpecAgent") if state.get(key)}


def _active_attempt(issue, root):
    with trusted(root):
        return flow.current_attempt(REPO_ID, issue)


def _validate_operations(state, attempt, generation, step):
    require(isinstance(state, dict), "Проверьте журнал операций дерева задачи.")
    for key in ("status", "repo_id", "issue", "issue_id", "attempt", "snapshot",
                "base_sha", "lane"):
        if key in attempt:
            require(state.get(key) == attempt[key], "Журнал операций не совпадает с выдачей.")
    require(state.get("issue") == attempt["issue"] and state.get("repo_id") == REPO_ID
            and state.get("issue_id") == attempt.get("issue_id")
            and state.get("attempt") == attempt["attempt"]
            and _hex(state.get("generation"), HEX32) and isinstance(state.get("done"), list)
            and (state.get("intent") is None or isinstance(state.get("intent"), dict))
            and (state.get("sending") is None or isinstance(state.get("sending"), str)),
            "Повреждён журнал операций дерева задачи.")
    require(state["generation"] == generation,
            "Поколение обращения устарело. Получите свежий контекст до обращения.")
    intent = state.get("intent")
    if intent is not None:
        expected = intent.get("expected")
        require(isinstance(expected, dict) and expected.get("command") == step,
                "Шаг не совпадает с незавершённой операцией. Сверьте журнал до обращения.")
    return state


def _review_unknown(root, target):
    with _directory(target):
        state, _ = Store(f"github-review-{REPO_ID}").snapshot()
    if not isinstance(state, dict):
        return False
    attempts = state.get("attempts")
    if not isinstance(attempts, dict):
        raise Failure("Повреждён журнал ревью дерева задачи.")
    return any(isinstance(row, dict) and row.get("status") in ("pending", "finishing")
               for row in attempts.values())


@contextmanager
def _directory(path):
    previous = _chdir(path)
    try:
        yield path
    finally:
        if Path.cwd() != previous:
            os.chdir(previous)


def _operations(root, attempt, generation, step):
    target = Path(TREES) / f"ai-{attempt['issue']}"
    require(not Path(TREES).is_symlink() and not target.is_symlink()
            and (target / ".git").is_file() and not (target / ".git").is_symlink(),
            "Не найдено проверенное дерево задачи.")
    with _directory(target):
        state, _ = Store("github-operations").snapshot()
    state = _validate_operations(state, attempt, generation, step)
    unknown = []
    if state.get("intent") is not None:
        unknown.append("write-unknown")
    if state.get("sending"):
        unknown.append("delivery-unknown")
    if _review_unknown(root, target):
        unknown.append("review-unknown")
    return state, unknown


def _subject(data):
    issue = data.get("issue")
    pr = data.get("pr")
    sha = data.get("sha")
    require(issue is None or positive(issue), "Проверьте номер задачи обращения.")
    require(pr is None or positive(pr), "Проверьте номер PR обращения.")
    require(sha is None or _hex(sha, HEX40), "Проверьте SHA обращения.")
    require(issue is not None or sha is not None,
            "Укажите задачу или SHA, к которой относится обращение.")
    return issue, pr, sha


def _identity(data):
    allowed = {"route", "role", "session", "issue", "pr", "sha", "attempt",
               "generation", "engagement", "step"}
    require(isinstance(data, dict) and {"route", "role", "session", "step"} <= data.keys()
            <= allowed, "Проверьте поля обращения и не передавайте команды допуска.")
    _reject_banned({key: data[key] for key in data if key not in {"role"} and key not in {"step"}})
    route = data["route"]
    role = data["role"]
    require(route in ROUTES, "Выберите маршрут primary или maintenance.")
    require(role in ROLE_NAMES, "Роль не может обращаться за решением ScheduleAgent.")
    step = _token(data["step"], "step")
    issue, pr, sha = _subject(data)
    session = data["session"]
    require(_hex(session, SESSION), "Проверьте сессию обращения.")
    if role in TASK_ROLES:
        require(issue is not None and _hex(data.get("attempt"), HEX32)
                and _hex(data.get("generation"), HEX32),
                "Для роли задачи нужны issue, attempt и generation.")
        require(data.get("engagement") is None, "Роль задачи связывается с выдачей, а не поручением.")
        return {"route": route, "role": role, "session": session, "issue": issue, "pr": pr,
                "sha": sha, "attempt": data["attempt"], "generation": data["generation"],
                "engagement": None, "step": step}
    require(data.get("attempt") is None and data.get("generation") is None,
            "Для роли без выдачи укажите идентификатор поручения, а не попытку.")
    require(_hex(data.get("engagement"), HEX32),
            "Для роли без выдачи нужен идентификатор поручения engagement.")
    return {"route": route, "role": role, "session": session, "issue": issue, "pr": pr,
            "sha": sha, "attempt": None, "generation": None,
            "engagement": data["engagement"], "step": step}


def _task_session(identity, state, root, oc):
    issue = identity["issue"]
    attempt = identity["attempt"]
    target = Path(TREES) / f"ai-{issue}"
    session = identity["session"]
    require(session not in _all_manifest_sessions(state),
            "Сессия ScheduleAgent или другой роли не может обращаться как роль задачи.")
    if identity["role"] == "develop":
        titles = (f"DevAgent · #{issue} {attempt}",
                  f"DevAgent · queue #{issue} {attempt}", f"queue #{issue} {attempt}")
        item = _verify_oc_session(oc, session, directory=target, titles=titles)
        require(item.get("title") in titles, "Подмена роли DevAgent отклонена.")
    else:
        item = _verify_oc_session(oc, session, directory=(root, target), titles=REVIEW_TITLES)
        require(session != state.get("SpecAgent") and session != state.get("PlanAgent")
                and session != state.get("ReleaseAgent") and session != state.get("Scheduler")
                and session != state.get("MaintenanceScheduler"),
                "Подмена роли ReviewAgent отклонена.")
    return item


def _manifest_binding(state, root, role, route):
    role_key = MANIFEST_ROLES[role]
    return [str(root), REPO_ID, state.get(role_key), state.get(SCHEDULERS[route])]


def _task_binding(state, root, route):
    return [str(root), REPO_ID, state.get(SCHEDULERS[route]),
            state.get("Scheduler"), state.get("MaintenanceScheduler"),
            state.get("PlanAgent"), state.get("ReleaseAgent"), state.get("SpecAgent")]


def trusted_context(data, *, oc, root=None, now=None):
    """Проверяет источник, роль, маршрут и условия по доверенным данным."""
    root = Path(ROOT if root is None else root)
    identity = _identity(data)
    role = identity["role"]
    route = identity["route"]
    if role == "plan-agent" or role == "release-agent":
        require(route == "primary", "Маршрут роли не совпадает с доверенной привязкой.")
    state = _workspace(root, oc)
    scheduler = _scheduler_session(state, route, root, oc)
    if role in MANIFEST_ROLES:
        session = _manifest_session(state, role, root, oc)
        require(identity["session"] == session,
                "Сессия роли не совпадает с доверенным манифестом workspace.")
        if role == "spec-agent" and identity["issue"] is not None:
            try:
                attempt = _active_attempt(identity["issue"], root)
            except Failure:
                attempt = None
            lane = attempt.get("lane", "primary") if attempt else "primary"
            require(route == lane, "Маршрут обращения не совпадает с выдачей задачи.")
        conditions = _digest(["decisions-context", REPO_ID, route, role, identity["session"],
                              identity["issue"], identity["pr"], identity["sha"],
                              identity["engagement"], identity["step"],
                              _manifest_binding(state, root, role, route)])
        return {**identity, "repo_id": REPO_ID, "scheduler": scheduler,
                "conditions": conditions, "unknown": [],
                "binding": _manifest_binding(state, root, role, route)}
    issue = identity["issue"]
    attempt = _active_attempt(issue, root)
    lane = attempt.get("lane", "primary")
    require(route == lane, "Маршрут обращения не совпадает с маршрутом выдачи.")
    require(attempt["attempt"] == identity["attempt"]
            and attempt["repo_id"] == REPO_ID and attempt["issue"] == issue
            and attempt["attempt"] == identity["attempt"],
            "Попытка обращения не совпадает с активной выдачей.")
    require(_hex(attempt.get("snapshot"), HEX64) and _hex(attempt.get("base_sha"), HEX40),
            "Повреждена выдача задачи.")
    _task_session(identity, state, root, oc)
    operations, unknown = _operations(root, attempt, identity["generation"], identity["step"])
    binding = _task_binding(state, root, route) + [
        str(TREES / f"ai-{issue}"), attempt["attempt"], attempt["snapshot"],
        attempt["base_sha"], operations["generation"], attempt.get("issue_id")]
    conditions = _digest(["decisions-context", REPO_ID, route, role, identity["session"],
                          issue, identity["pr"], identity["sha"], identity["attempt"],
                          identity["generation"], identity["step"], binding, operations])
    return {**identity, "repo_id": REPO_ID, "scheduler": scheduler,
            "conditions": conditions, "unknown": unknown, "binding": binding,
            "attempt_record": attempt}


def _request_marker(request_id):
    return f"<!-- ai-toolchain:decision-request {request_id} -->"


def _decision_core(decision, request):
    require(isinstance(decision, dict), "Передайте решение ScheduleAgent.")
    _reject_banned(decision)
    kind = decision.get("kind")
    require(kind in KINDS, "Неизвестный вид решения ScheduleAgent.")
    if kind == "escalate":
        fields = {"kind", "rationale", "executor", "next_check", "success", "owner_question"}
    else:
        fields = {"kind", "rationale", "executor", "action", "next_check", "success"}
    require(set(decision) == fields, "Решение содержит недопустимые поля.")
    rationale = _text(decision["rationale"], "rationale", 2000)
    executor = decision["executor"]
    next_check = _text(decision["next_check"], "next_check", 1000)
    success = _text(decision["success"], "success", 1000)
    if kind == "escalate":
        require(executor == "owner", "Эскалация адресуется владельцу.")
        question = decision["owner_question"]
        require(isinstance(question, dict)
                and set(question) == {"reason", "options", "recommendation", "continuation"},
                "Проверьте поля эскалации владельцу.")
        reason = question["reason"]
        require(reason in REASONS, "Укажите допустимую причину эскалации.")
        options = question["options"]
        require(isinstance(options, list) and 2 <= len(options) <= 8,
                "Для эскалации нужны минимум два варианта.")
        normalized = []
        for option in options:
            require(isinstance(option, dict) and set(option) == {"label", "effect"},
                    "Проверьте варианты эскалации.")
            normalized.append({"label": _text(option["label"], "option.label", 240),
                               "effect": _text(option["effect"], "option.effect", 1000)})
        return {"kind": kind, "rationale": rationale, "executor": executor, "action": None,
                "next_check": next_check, "success": success,
                "owner_question": {
                    "reason": reason, "options": normalized,
                    "recommendation": _text(question["recommendation"], "recommendation", 1000),
                    "continuation": _text(question["continuation"], "continuation", 1000)}}
    require(executor == request["role"], "Исполнитель решения должен совпадать с исходной ролью.")
    action = decision["action"]
    require(isinstance(action, dict), "Проверьте действие решения.")
    type_ = action.get("type")
    require(type_ in ACTION_TYPES, "Решение допускает только обратимое действие в пределах мандата.")
    if kind == "reconcile":
        require(type_ == "verify", "При неизвестной записи допускается только сверка.")
        require(set(action) == {"type", "scope"}, "Проверьте сверку в решении.")
        normalized_action = {"type": "verify",
                             "scope": _text(action["scope"], "action.scope", 1000)}
    elif type_ == "wait":
        require(set(action) == {"type", "until"}, "Проверьте действие ожидания.")
        normalized_action = {"type": "wait", "until": _time(action["until"], "action.until")}
    elif type_ == "verify":
        require(set(action) == {"type", "scope"}, "Проверьте действие сверки.")
        normalized_action = {"type": "verify",
                             "scope": _text(action["scope"], "action.scope", 1000)}
    elif type_ == "choose":
        require(set(action) == {"type", "option"}, "Проверьте выбор обратимого варианта.")
        normalized_action = {"type": "choose",
                             "option": _text(action["option"], "action.option", 1000)}
    elif type_ == "reorder":
        require(set(action) == {"type", "steps"}, "Проверьте перестановку шагов.")
        steps = action["steps"]
        require(isinstance(steps, list) and 2 <= len(steps) <= 16,
                "Для перестановки нужны минимум два шага.")
        normalized_action = {"type": "reorder",
                             "steps": [_token(value, "action.steps") for value in steps]}
        require(len(set(normalized_action["steps"])) == len(normalized_action["steps"]),
                "Шаги перестановки не должны повторяться.")
    else:
        require(set(action) == {"type", "resource"}, "Проверьте запрос штатного восстановления.")
        resource = _token(action["resource"], "action.resource")
        require(resource.casefold() not in BANNED_KEYS
                and resource not in ("retry", "repeat", "replay"),
                "Запрос восстановления не выполняет повтор записи.")
        normalized_action = {"type": "request-recovery", "resource": resource}
    return {"kind": kind, "rationale": rationale, "executor": executor,
            "action": normalized_action, "next_check": next_check, "success": success,
            "owner_question": None}


def _decision_marker(request_id, core):
    return (f"<!-- ai-toolchain:decision-answer {request_id} "
            f"{_digest(core)[:32]} -->")


def empty_state():
    return {"schema": SCHEMA, "repo_id": REPO_ID, "requests": {},
            "metrics": {"requests": 0, "decisions": 0, "escalations": 0,
                        "reconciles": 0, "stale": 0}}


def _validate_delivery(value, name, marker):
    require(isinstance(value, dict) and set(value) == {"status", "marker", "at"}
            and value["status"] in DELIVERY and value["marker"] == marker
            and nonnegative(value["at"]), f"Повреждена доставка {name}.")
    return value


def _validate_decision(key, row, request):
    decision = row["decision"]
    if decision is None:
        return
    core_keys = {"kind", "rationale", "executor", "action", "next_check", "success",
                 "owner_question", "conditions", "recorded_by", "at", "delivery", "outcome"}
    require(isinstance(decision, dict) and set(decision) == core_keys
            and isinstance(decision["conditions"], str)
            and _hex(decision["conditions"], HEX64)
            and decision["conditions"] == request["conditions"]
            and isinstance(decision["recorded_by"], str)
            and _hex(decision["recorded_by"], SESSION) and nonnegative(decision["at"])
            and (decision["outcome"] is None or isinstance(decision["outcome"], dict)
                 and set(decision["outcome"]) == {"body", "at"}
                 and isinstance(decision["outcome"]["body"], str)
                 and nonnegative(decision["outcome"]["at"])),
            "Повреждено решение ScheduleAgent.")
    core_input = {"kind": decision["kind"], "rationale": decision["rationale"],
                  "executor": decision["executor"], "next_check": decision["next_check"],
                  "success": decision["success"]}
    if decision["kind"] == "escalate":
        core_input["owner_question"] = decision["owner_question"]
    else:
        core_input["action"] = decision["action"]
    core = _decision_core(core_input, request)
    require(core == {"kind": decision["kind"], "rationale": decision["rationale"],
                     "executor": decision["executor"], "action": decision["action"],
                     "next_check": decision["next_check"], "success": decision["success"],
                     "owner_question": decision["owner_question"]},
            "Повреждено решение ScheduleAgent.")
    if decision["outcome"] is not None:
        _text(decision["outcome"]["body"], "outcome", 2000)
    marker = _decision_marker(key, core)
    _validate_delivery(decision["delivery"], "ответа", marker)


def _request_keys():
    return {"id", "repo_id", "route", "role", "session", "issue", "pr", "sha", "attempt",
            "generation", "engagement", "step", "conditions", "question", "facts",
            "write_boundary", "deadline", "recommendation", "created_at", "updated_at",
            "request_delivery", "decision"}


def validate_state(state):
    require(isinstance(state, dict)
            and set(state) == {"schema", "repo_id", "requests", "metrics"}
            and state["schema"] == SCHEMA and state["repo_id"] == REPO_ID
            and isinstance(state["requests"], dict), "Повреждён журнал обращений и решений.")
    metrics = state["metrics"]
    require(isinstance(metrics, dict)
            and set(metrics) == {"requests", "decisions", "escalations", "reconciles", "stale"}
            and all(nonnegative(metrics[key]) for key in metrics),
            "Повреждён журнал обращений и решений.")
    for key, row in state["requests"].items():
        require(isinstance(row, dict) and set(row) == _request_keys()
                and key == row["id"] and _hex(key, HEX32)
                and row["repo_id"] == REPO_ID and row["route"] in ROUTES
                and row["role"] in ROLE_NAMES and _hex(row["session"], SESSION)
                and (row["issue"] is None or positive(row["issue"]))
                and (row["pr"] is None or positive(row["pr"]))
                and (row["sha"] is None or _hex(row["sha"], HEX40))
                and (row["issue"] is not None or row["sha"] is not None)
                and (row["attempt"] is None or _hex(row["attempt"], HEX32))
                and (row["generation"] is None or _hex(row["generation"], HEX32))
                and (row["engagement"] is None or _hex(row["engagement"], HEX32))
                and (row["role"] in TASK_ROLES and row["attempt"] is not None
                     and row["generation"] is not None and row["engagement"] is None
                     or row["role"] in MANIFEST_ROLES and row["attempt"] is None
                     and row["generation"] is None and row["engagement"] is not None)
                and isinstance(row["step"], str) and TOKEN.fullmatch(row["step"])
                and isinstance(row["conditions"], str) and _hex(row["conditions"], HEX64)
                and positive(row["deadline"])
                and nonnegative(row["created_at"]) and nonnegative(row["updated_at"]),
                "Повреждён журнал обращений и решений.")
        _text(row["question"], "question", 2000)
        require(isinstance(row["facts"], list) and 1 <= len(row["facts"]) <= 16,
                "Повреждён журнал обращений и решений.")
        for item in row["facts"]:
            require(isinstance(item, str), "Повреждён журнал обращений и решений.")
            _text(item, "facts", 500)
        _text(row["write_boundary"], "write_boundary", 1000)
        _text(row["recommendation"], "recommendation", 1000)
        _validate_delivery(row["request_delivery"], "обращения", _request_marker(key))
        _validate_decision(key, row, row)
    return state


@contextmanager
def _errors():
    try:
        yield
    except OSError:
        raise Failure("Не удалось сохранить журнал обращений и решений.") from None


def load_state(root=None):
    with trusted(root):
        state, _ = Store(SERVICE).snapshot()
    return empty_state() if state is None else validate_state(state)


def _save(store, lock, previous, state):
    validate_state(state)
    with store.stage(state, previous, lock) as staged:
        staged.install()
    with _errors():
        os.fsync(lock[0])


def _with_store(mutate, *, root=None, retries=20, pause=0.05):
    with trusted(root):
        store = Store(SERVICE)
        for attempt in range(retries + 1):
            try:
                with store.locked() as lock:
                    state, previous = store.snapshot()
                    state = empty_state() if state is None else validate_state(state)
                    result = mutate(state)
                    if isinstance(result, tuple) and len(result) == 2 and type(result[1]) is bool:
                        _, changed = result
                        if changed:
                            _save(store, lock, previous, state)
                        return result
                    if result is not False:
                        _save(store, lock, previous, state)
                    return result
            except Failure as exc:
                if "занято" not in str(exc) or attempt == retries:
                    raise
                time.sleep(pause)


def _summary(row, now=None):
    now = int(time.time()) if now is None else now
    state = _state_of(row, now)
    return {"request": row["id"], "role": row["role"], "route": row["route"],
            "step": row["step"], "state": state,
            "conditions": row["conditions"], "deadline": _iso(row["deadline"])}


def _state_of(row, now):
    delivery = row["request_delivery"]["status"]
    if delivery in ("prepared", "sending", "uncertain"):
        return "reconcile-request"
    if now > row["deadline"] and row["decision"] is None:
        return "expired"
    decision = row["decision"]
    if decision is None:
        return "awaiting-decision"
    answer = decision["delivery"]["status"]
    if answer in ("prepared", "sending", "uncertain"):
        return "reconcile-answer"
    if answer == "stale":
        return "stale"
    if decision["kind"] == "escalate":
        return "escalated"
    if decision["outcome"] is not None:
        return "completed"
    return "decided"


def _reason(row, now):
    state = _state_of(row, now)
    decision = row["decision"]
    if state == "awaiting-decision":
        return "request-sent"
    if state == "reconcile-request":
        return "request-delivery:" + row["request_delivery"]["status"]
    if state == "expired":
        return "deadline-expired"
    if state == "reconcile-answer":
        return "answer-delivery:" + decision["delivery"]["status"]
    if state == "stale":
        return "conditions-changed"
    if state == "escalated":
        return "owner-escalation"
    if state == "completed":
        return "result-recorded"
    return "decision:" + decision["kind"]


def report(root=None, now=None):
    state = load_state(root)
    now = int(time.time()) if now is None else now
    pending = []
    for key in sorted(state["requests"]):
        row = state["requests"][key]
        current = _state_of(row, now)
        if current == "completed":
            continue
        decision = row["decision"]
        if decision and decision["kind"] == "escalate":
            continuation = decision["owner_question"]["continuation"]
        elif decision:
            continuation = decision["next_check"]
        else:
            continuation = "Дождаться решения до " + _iso(row["deadline"])
        pending.append({"request": key, "role": row["role"], "route": row["route"],
                        "state": current, "reason": _reason(row, now),
                        "continuation": continuation})
    return {**state["metrics"], "pending": pending}


def _request_text(row):
    facts = "\n".join("- " + item for item in row["facts"])
    return "\n".join([
        f"Обращение к ScheduleAgent {row['route']} от роли {row['role']}.",
        f"Идентификатор: {row['id']}. Версия условий: {row['conditions']}.",
        f"Задача/PR/SHA: {row['issue']}/{row['pr']}/{row['sha']}. "
        f"Попытка: {row['attempt']}. Поколение: {row['generation']}. "
        f"Поручение: {row['engagement']}. Шаг: {row['step']}.",
        f"Срок: {_iso(row['deadline'])}. Рекомендация: {row['recommendation']}.",
        f"Вопрос: {row['question']}",
        "Проверенные факты:", facts,
        f"Граница внешней записи: {row['write_boundary']}",
        "Проверь источник, роль и маршрут по доверенным данным. Не меняй допуск, "
        "паузу, права, метки, роли и таймер. Решение сохрани и доставь через: "
        f"/bin/sh {Path(ROOT) / 'hack/scripts/decision-cli.sh'} decide. "
        "При неизвестной записи или доставке доступна только сверка.",
        _request_marker(row["id"]),
    ])


def _answer_text(row):
    decision = row["decision"]
    lines = [
        f"Решение ScheduleAgent по обращению {row['id']} для роли {row['role']}.",
        f"Вид: {decision['kind']}. Исполнитель: {decision['executor']}.",
        f"Основание: {decision['rationale']}",
    ]
    if decision["action"] is not None:
        action = decision["action"]
        if action["type"] == "wait":
            lines.append(f"Действие: ожидать до {_iso(action['until'])}.")
        elif action["type"] == "verify":
            lines.append(f"Действие: только сверка: {action['scope']}.")
        elif action["type"] == "choose":
            lines.append(f"Действие: выбрать обратимый вариант: {action['option']}.")
        elif action["type"] == "reorder":
            lines.append("Действие: переставить независимые шаги: " + ", ".join(action["steps"]))
        else:
            lines.append(f"Действие: запросить штатное восстановление: {action['resource']}.")
    else:
        question = decision["owner_question"]
        lines.append("Эскалация владельцу: " + question["reason"] + ".")
        for option in question["options"]:
            lines.append(f"- {option['label']}: {option['effect']}")
        lines.append("Рекомендация: " + question["recommendation"])
        lines.append("Условие продолжения: " + question["continuation"])
    lines += [
        f"Условие следующей сверки: {decision['next_check']}",
        f"Критерий успеха: {decision['success']}",
        f"Версия условий: {decision['conditions']}",
        f"Проверь актуальность через /bin/sh {Path(ROOT) / 'hack/scripts/decision-cli.sh'} answer "
        "и сообщи результат командой result. Решение не даёт допуска, не снимает паузу "
        "и не подтверждает внешний эффект. Не меняй права, роли, метки и таймер.",
        decision["delivery"]["marker"],
    ]
    return "\n".join(lines)


def _find_marker(oc, session, marker):
    try:
        messages = oc("get", f"/api/session/{session}/message?order=desc&limit=100")
    except (Failure, OSError, KeyError, TypeError, ValueError):
        raise Failure("Не удалось сверить доставку сообщения. Повтор записи запрещён.") from None
    require(isinstance(messages, list), "Неполные данные сессии для сверки доставки.")
    matches = sum(1 for item in messages
                  if marker in json.dumps(item, ensure_ascii=False, sort_keys=True))
    require(matches <= 1, "Несколько сообщений с одним маркером. Сверьте сессию.")
    return matches == 1


def _deliver(oc, row, kind, now, root):
    """Доставляет обращение или ответ один раз; неизвестный результат только сверяет."""
    if kind == "request":
        delivery = row["request_delivery"]
        session = row["_scheduler"]
        marker = _request_marker(row["id"])
        text = _request_text(row)
    else:
        delivery = row["decision"]["delivery"]
        session = row["session"]
        marker = delivery["marker"]
        text = _answer_text(row)
    if delivery["status"] == "sent":
        return delivery
    if delivery["status"] in ("sending", "uncertain"):
        if _find_marker(oc, session, marker):
            def confirm(state):
                current = state["requests"][row["id"]]
                target = current["request_delivery"] if kind == "request" else current["decision"]["delivery"]
                require(target["marker"] == marker, "Маркер доставки изменился.")
                target["status"] = "sent"
                target["at"] = now
                current["updated_at"] = now
                return dict(current)

            _mutate(confirm, root)
            return {"status": "sent", "marker": marker, "at": now}
        raise Failure("Результат доставки неизвестен. Сверьте существующую сессию до повтора.")
    require(delivery["status"] == "prepared", "Сверьте состояние доставки до повтора.")

    def begin(state):
        current = state["requests"][row["id"]]
        target = current["request_delivery"] if kind == "request" else current["decision"]["delivery"]
        require(target["status"] == "prepared", "Сверьте состояние доставки до повтора.")
        target["status"] = "sending"
        target["at"] = now
        current["updated_at"] = now
        return dict(current)

    _mutate(begin, root)
    try:
        oc("post", f"/api/session/{session}/prompt", {"text": text})
    except (Failure, OSError, KeyError, TypeError, ValueError):
        def uncertain(state):
            current = state["requests"][row["id"]]
            target = current["request_delivery"] if kind == "request" else current["decision"]["delivery"]
            if target["status"] == "sending":
                target["status"] = "uncertain"
                target["at"] = now
                current["updated_at"] = now
            return dict(current)

        _mutate(uncertain, root)
        raise Failure("Результат доставки неизвестен. Сверьте существующую сессию до повтора.") from None

    def confirm(state):
        current = state["requests"][row["id"]]
        target = current["request_delivery"] if kind == "request" else current["decision"]["delivery"]
        require(target["status"] == "sending", "Сверьте состояние доставки после отправки.")
        target["status"] = "sent"
        target["at"] = now
        current["updated_at"] = now
        return dict(current)

    _mutate(confirm, root)
    return {"status": "sent", "marker": marker, "at": now}


def _mutate(mutate, root, retries=20, pause=0.05):
    return _with_store(mutate, root=root, retries=retries, pause=pause)


IDENTITY_KEYS = ("route", "role", "session", "issue", "pr", "sha", "attempt",
                 "generation", "engagement", "step")


def _request_payload(data):
    allowed = {"id", *IDENTITY_KEYS, "conditions", "question", "facts",
               "write_boundary", "deadline", "recommendation"}
    required = {"route", "role", "session", "step", "conditions", "question", "facts",
                "write_boundary", "deadline", "recommendation"}
    require(isinstance(data, dict) and required <= data.keys() <= allowed,
            "Проверьте поля обращения.")
    identity = _identity({key: data[key] for key in IDENTITY_KEYS if key in data})
    require(_hex(data["conditions"], HEX64), "Передайте версию условий из доверенного контекста.")
    question = _text(data["question"], "question", 2000)
    facts = data["facts"]
    require(isinstance(facts, list) and 1 <= len(facts) <= 16,
            "Обращение должно содержать проверенные факты.")
    facts = [_text(item, "facts", 500) for item in facts]
    boundary = _text(data["write_boundary"], "write_boundary", 1000)
    recommendation = _text(data["recommendation"], "recommendation", 1000)
    deadline = _time(data["deadline"], "deadline")
    explicit_id = data.get("id")
    require(explicit_id is None or _hex(explicit_id, HEX32), "Проверьте идентификатор обращения.")
    return {"id": explicit_id, "identity": identity, "conditions": data["conditions"],
            "question": question, "facts": facts, "write_boundary": boundary,
            "deadline": deadline, "recommendation": recommendation}


def _request_id(payload):
    if payload["id"] is not None:
        return payload["id"]
    identity = payload["identity"]
    return _digest(["decision-request", REPO_ID, identity["route"], identity["role"],
                    identity["issue"], identity["pr"], identity["sha"], identity["attempt"],
                    identity["engagement"], identity["step"]])[:32]


def request(data, *, oc, root=None, now=None):
    root = Path(ROOT if root is None else root)
    now = int(time.time()) if now is None else now
    require(nonnegative(now), "Проверьте время обращения.")
    payload = _request_payload(data)
    identity_data = {key: data[key] for key in IDENTITY_KEYS if key in data}
    context = trusted_context(identity_data, oc=oc, root=root, now=now)
    require(payload["conditions"] == context["conditions"],
            "Версия условий не совпадает с доверенными данными. Получите свежий контекст.")
    require(payload["deadline"] > now, "Срок обращения истёк.")
    request_id = _request_id(payload)
    identity = payload["identity"]
    row_fields = {
        "id": request_id, "repo_id": REPO_ID, "route": identity["route"],
        "role": identity["role"], "session": identity["session"],
        "issue": identity["issue"], "pr": identity["pr"], "sha": identity["sha"],
        "attempt": identity["attempt"], "generation": identity["generation"],
        "engagement": identity["engagement"], "step": identity["step"],
        "conditions": payload["conditions"], "question": payload["question"],
        "facts": payload["facts"], "write_boundary": payload["write_boundary"],
        "deadline": payload["deadline"], "recommendation": payload["recommendation"],
    }

    def create(state):
        previous = state["requests"].get(request_id)
        if previous is not None:
            same = all(previous[key] == value for key, value in row_fields.items())
            if same:
                return dict(previous), False
            raise Failure("Обращение с этим идентификатором уже изменилось. "
                          "Условия изменились; нужна новая сверка.")
        row = {
            **row_fields, "created_at": now, "updated_at": now,
            "request_delivery": {"status": "prepared", "marker": _request_marker(request_id),
                                 "at": now},
            "decision": None,
        }
        state["requests"][request_id] = row
        state["metrics"]["requests"] += 1
        return dict(row), True

    row, _ = _mutate(lambda state: create(state), root)
    row = dict(row, _scheduler=context["scheduler"])
    try:
        _deliver(oc, row, "request", now, root)
    except Failure:
        raise
    latest = load_state(root)["requests"][request_id]
    if latest["request_delivery"]["status"] != "sent":
        raise Failure("Доставка обращения не подтверждена. Сверьте ScheduleAgent до повтора.")
    return _summary(latest, now)


def _scheduler_actor(data, *, oc, root):
    require(isinstance(data, dict) and {"route", "session"} <= data.keys()
            <= {"route", "session"}, "Проверьте поля запроса ScheduleAgent.")
    require(data["route"] in ROUTES, "Выберите маршрут primary или maintenance.")
    require(_hex(data["session"], SESSION), "Проверьте сессию ScheduleAgent.")
    state = _workspace(root, oc)
    expected = _scheduler_session(state, data["route"], root, oc)
    require(data["session"] == expected, "Сессия не является ScheduleAgent этого маршрута.")
    return data["route"], expected


def pending(data, *, oc, root=None, now=None):
    root = Path(ROOT if root is None else root)
    now = int(time.time()) if now is None else now
    route, _ = _scheduler_actor(data, oc=oc, root=root)
    state = load_state(root)
    rows = []
    for key in sorted(state["requests"]):
        row = state["requests"][key]
        if row["route"] != route:
            continue
        current = _state_of(row, now)
        if current in ("completed", "decided", "escalated"):
            continue
        rows.append(_summary(row, now))
    return rows


def show(data, *, oc, root=None):
    root = Path(ROOT if root is None else root)
    require(isinstance(data, dict) and set(data) == {"request", "route", "session"},
            "Проверьте поля просмотра обращения.")
    route, _ = _scheduler_actor({"route": data["route"], "session": data["session"]},
                                oc=oc, root=root)
    require(_hex(data["request"], HEX32), "Проверьте идентификатор обращения.")
    row = load_state(root)["requests"].get(data["request"])
    require(row is not None and row["route"] == route, "Обращение не найдено для маршрута.")
    return row


def decide(data, *, oc, root=None, now=None):
    root = Path(ROOT if root is None else root)
    now = int(time.time()) if now is None else now
    require(nonnegative(now), "Проверьте время решения.")
    require(isinstance(data, dict) and set(data) == {"request", "route", "session", "decision"},
            "Проверьте поля решения ScheduleAgent.")
    route, scheduler = _scheduler_actor({"route": data["route"], "session": data["session"]},
                                        oc=oc, root=root)
    request_id = data["request"]
    require(_hex(request_id, HEX32), "Проверьте идентификатор обращения.")
    current_state = load_state(root)
    existing = current_state["requests"].get(request_id)
    require(existing is not None and existing["route"] == route,
            "Обращение не найдено для маршрута ScheduleAgent.")
    if existing["request_delivery"]["status"] in ("prepared", "sending", "uncertain"):
        raise Failure("Доставка обращения не подтверждена. Сверьте её до решения.")
    identity = {key: existing[key] for key in
                ("route", "role", "session", "issue", "pr", "sha", "attempt",
                 "generation", "engagement", "step")}
    context = trusted_context(identity, oc=oc, root=root, now=now)
    require(context["conditions"] == existing["conditions"],
            "Условия обращения изменились. Решение устарело; нужна новая сверка.")
    require(now <= existing["deadline"], "Срок обращения истёк. Нужна новая сверка.")
    core = _decision_core(data["decision"], existing)
    if context["unknown"] and core["kind"] != "reconcile":
        raise Failure("Неизвестный результат записи или доставки. Допустима только сверка.")
    if core["kind"] == "reconcile" and not context["unknown"]:
        require(core["action"]["type"] == "verify", "Сверка не выполняет внешних вызовов.")

    decision_fields = {
        **core, "conditions": existing["conditions"], "recorded_by": scheduler,
        "at": now, "outcome": None,
    }
    stored_core = {key: core[key] for key in
                   ("kind", "rationale", "executor", "action", "next_check", "success",
                    "owner_question")}
    marker = _decision_marker(request_id, stored_core)
    decision_fields["delivery"] = {"status": "prepared", "marker": marker, "at": now}

    def record(state):
        row = state["requests"].get(request_id)
        require(row is not None and row["route"] == route, "Обращение не найдено.")
        previous = row["decision"]
        if previous is not None:
            same = all(previous[key] == value for key, value in stored_core.items()) and \
                previous["conditions"] == existing["conditions"] and \
                previous["recorded_by"] == scheduler
            if not same:
                raise Failure("Решение уже сохранено. Новое решение требует нового обращения.")
            if previous["delivery"]["status"] == "stale":
                raise Failure("Решение устарело. Нужна новая сверка.")
            return dict(row), False
        decision = {**stored_core, **{key: decision_fields[key] for key in
                                      ("conditions", "recorded_by", "at", "delivery", "outcome")}}
        row["decision"] = decision
        row["updated_at"] = now
        state["metrics"]["decisions"] += 1
        if core["kind"] == "escalate":
            state["metrics"]["escalations"] += 1
        if core["kind"] == "reconcile":
            state["metrics"]["reconciles"] += 1
        return dict(row), True

    row, created = _mutate(lambda state: record(state), root)
    if not created and row["decision"]["delivery"]["status"] == "stale":
        raise Failure("Решение устарело. Нужна новая сверка.")
    if created:
        context = trusted_context(identity, oc=oc, root=root, now=now)
        if context["conditions"] != existing["conditions"]:
            def stale(state):
                row_now = state["requests"][request_id]
                if row_now["decision"] is not None:
                    row_now["decision"]["delivery"]["status"] = "stale"
                    row_now["updated_at"] = now
                    state["metrics"]["stale"] += 1
                return dict(row_now)

            _mutate(stale, root)
            raise Failure("Условия изменились до доставки ответа. Решение устарело.")
    try:
        _deliver(oc, row, "answer", now, root)
    except Failure:
        raise
    latest = load_state(root)["requests"][request_id]
    if latest["decision"]["delivery"]["status"] != "sent":
        raise Failure("Доставка решения не подтверждена. Сверьте роль до повтора.")
    return _summary(latest, now)


def _requester_actor(data, root, oc, now, *, keys):
    require(isinstance(data, dict) and keys <= data.keys() <= keys,
            "Проверьте поля команды роли.")
    request_id = data["request"]
    require(_hex(request_id, HEX32), "Проверьте идентификатор обращения.")
    session = data["session"]
    require(_hex(session, SESSION), "Проверьте сессию роли.")
    row = load_state(root)["requests"].get(request_id)
    require(row is not None, "Обращение не найдено.")
    require(row["session"] == session, "Сессия не совпадает с исходной проверенной ролью.")
    identity = {key: row[key] for key in
                ("route", "role", "session", "issue", "pr", "sha", "attempt",
                 "generation", "engagement", "step")}
    context = trusted_context(identity, oc=oc, root=root, now=now)
    require(context["conditions"] == row["conditions"],
            "Условия обращения изменились. Ответ устарел; нужна новая сверка.")
    return row, context


def _requester_binding(row, root, oc):
    """Проверяет сессию и роль результата без требования прежних условий."""
    state = _workspace(root, oc)
    _scheduler_session(state, row["route"], root, oc)
    identity = {key: row[key] for key in
                ("route", "role", "session", "issue", "pr", "sha", "attempt",
                 "generation", "engagement", "step")}
    if row["role"] in MANIFEST_ROLES:
        session = _manifest_session(state, row["role"], root, oc)
        require(row["session"] == session, "Сессия роли не совпадает с манифестом workspace.")
        return
    attempt = _active_attempt(row["issue"], root)
    require(attempt.get("lane", "primary") == row["route"],
            "Маршрут роли изменился. Сверьте выдачу.")
    require(attempt["attempt"] == row["attempt"] and attempt["repo_id"] == REPO_ID
            and attempt["issue"] == row["issue"],
            "Попытка роли изменилась. Сверьте выдачу.")
    _task_session(identity, state, root, oc)


def answer(data, *, oc, root=None, now=None):
    root = Path(ROOT if root is None else root)
    now = int(time.time()) if now is None else now
    row, _ = _requester_actor(data, root, oc, now, keys={"request", "session"})
    decision = row["decision"]
    require(decision is not None, "Решение ScheduleAgent ещё не сохранено.")
    require(decision["delivery"]["status"] == "sent",
            "Доставка ответа не подтверждена. Доступна только сверка.")
    require(now <= row["deadline"], "Срок обращения истёк. Нужна новая сверка.")
    return {"request": row["id"], "role": row["role"], "route": row["route"],
            "conditions": row["conditions"], "kind": decision["kind"],
            "rationale": decision["rationale"], "executor": decision["executor"],
            "action": decision["action"], "next_check": decision["next_check"],
            "success": decision["success"], "owner_question": decision["owner_question"],
            "recorded_at": decision["at"],
            "outcome": decision["outcome"]}


def result(data, *, oc, root=None, now=None):
    root = Path(ROOT if root is None else root)
    now = int(time.time()) if now is None else now
    require(isinstance(data, dict) and set(data) == {"request", "session", "outcome"},
            "Проверьте поля результата роли.")
    body = _text(data["outcome"], "outcome", 2000)
    request_id = data["request"]
    require(_hex(request_id, HEX32) and _hex(data["session"], SESSION),
            "Проверьте идентификатор обращения и сессию роли.")
    row = load_state(root)["requests"].get(request_id)
    require(row is not None and row["session"] == data["session"],
            "Сессия не совпадает с исходной проверенной ролью.")
    _requester_binding(row, root, oc)
    decision = row["decision"]
    require(decision is not None and decision["delivery"]["status"] == "sent",
            "Решение ScheduleAgent не доставлено.")

    def record(state):
        current = state["requests"][request_id]
        require(current["decision"] is not None, "Решение не найдено.")
        previous = current["decision"]["outcome"]
        if previous is not None:
            if previous["body"] == body:
                return dict(previous)
            raise Failure("Результат уже сохранён. Новый результат требует нового обращения.")
        current["decision"]["outcome"] = {"body": body, "at": now}
        current["updated_at"] = now
        return dict(current["decision"]["outcome"])

    return _mutate(record, root)


def reconcile(data, *, oc, root=None, now=None):
    root = Path(ROOT if root is None else root)
    now = int(time.time()) if now is None else now
    require(nonnegative(now), "Проверьте время сверки.")
    require(isinstance(data, dict) and set(data) == {"request", "route", "session"},
            "Проверьте поля сверки доставки.")
    route, scheduler = _scheduler_actor({"route": data["route"], "session": data["session"]},
                                        oc=oc, root=root)
    request_id = data["request"]
    require(_hex(request_id, HEX32), "Проверьте идентификатор обращения.")
    row = load_state(root)["requests"].get(request_id)
    require(row is not None and row["route"] == route,
            "Обращение не найдено для маршрута.")
    if row["request_delivery"]["status"] in ("sending", "uncertain"):
        marker = row["request_delivery"]["marker"]
        if not _find_marker(oc, scheduler, marker):
            raise Failure("Результат доставки обращения неизвестен. Повтор запрещён до подтверждения.")

        def confirm_request(state):
            current = state["requests"][request_id]
            require(current["request_delivery"]["marker"] == marker,
                    "Маркер обращения изменился.")
            current["request_delivery"]["status"] = "sent"
            current["request_delivery"]["at"] = now
            current["updated_at"] = now
            return dict(current)

        _mutate(confirm_request, root)

    row = load_state(root)["requests"][request_id]
    if row["decision"] is not None and row["decision"]["delivery"]["status"] in ("sending", "uncertain"):
        marker = row["decision"]["delivery"]["marker"]
        if not _find_marker(oc, row["session"], marker):
            raise Failure("Результат доставки ответа неизвестен. Повтор запрещён до подтверждения.")

        def confirm_answer(state):
            current = state["requests"][request_id]
            require(current["decision"]["delivery"]["marker"] == marker,
                    "Маркер ответа изменился.")
            current["decision"]["delivery"]["status"] = "sent"
            current["decision"]["delivery"]["at"] = now
            current["updated_at"] = now
            return dict(current)

        _mutate(confirm_answer, root)

    return _summary(load_state(root)["requests"][request_id], now)
