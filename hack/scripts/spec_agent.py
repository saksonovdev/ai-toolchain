"""Уточнение требований SpecAgent до реализации и во время попытки.

Модуль не обращается к GitHub, OpenCode или Keychain. Он проверяет
структурированный результат роли, хранит вопросы и ответы владельца
в доверенной копии и считает наблюдаемые показатели этапа.
"""

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import time

from local_config import Failure, Store


ROOT = Path(__file__).resolve().parents[2]
REPO_ID = 1483171763
OWNER_ID = 226251363
SERVICE = "github-spec-agent"
SCHEMA = 1
MAX_QUESTIONS = 8
MAX_OPTIONS = 8
HEX32 = re.compile(r"[0-9a-f]{32}")
HEX40 = re.compile(r"[0-9a-f]{40}")
HEX64 = re.compile(r"[0-9a-f]{64}")
REASONS = ("scope", "acceptance", "rights", "owner-decision", "irreversible")
LIMITS = ("scope", "acceptance", "rights", "owner-decision", "irreversible")
KINDS = ("ready", "decision", "question")
MARKER = "ai-toolchain:spec-question"
REQUEST_STATUS = ("sending", "sent", "uncertain")
DELIVERY_STATUS = ("prepared", "sending", "sent", "uncertain")
RULES = ("docs/agents/autodev.md", "docs/agents/spec-agent.md")


def require(condition, message="Сверьте результат SpecAgent и вопрос владельцу."):
    if not condition:
        raise Failure(message)


def positive(value):
    return type(value) is int and 0 < value < 2 ** 63


def nonnegative(value):
    return type(value) is int and 0 <= value < 2 ** 63


def _text(value, limit=4000):
    require(isinstance(value, str) and 0 < len(value) <= limit
            and not any(ord(char) < 32 and char not in "\n\t" for char in value)
            and value == value.strip(), "Проверьте текст решения SpecAgent.")
    return value


def _text_list(value, name, *, limit=4000, max_items=32):
    require(isinstance(value, list) and 1 <= len(value) <= max_items
            and all(isinstance(item, str) and 0 < len(item) <= limit
                    and item == item.strip()
                    and not any(ord(char) < 32 for char in item)
                    for item in value), f"Проверьте поле {name} решения SpecAgent.")
    return list(value)


def _options(value):
    require(isinstance(value, list) and 2 <= len(value) <= MAX_OPTIONS,
            "Нужны минимум два варианта ответа для владельца.")
    result = []
    for item in value:
        require(isinstance(item, dict) and set(item) == {"label", "effect"},
                "Проверьте варианты ответа владельцу.")
        result.append({"label": _text(item["label"], 240),
                       "effect": _text(item["effect"], 1000)})
    return result


def normalize(result):
    """Проверяет контракт результата SpecAgent без права менять допуски."""
    require(isinstance(result, dict), "Проверьте формат результата SpecAgent.")
    kind = result.get("kind")
    require(kind in KINDS, "Неизвестный вид результата SpecAgent.")
    if kind == "ready":
        require(set(result) == {"kind", "references"},
                "Результат SpecAgent содержит недопустимые поля.")
        return {"kind": "ready", "references": _text_list(result["references"], "references")}
    if kind == "decision":
        fields = {"kind", "references", "rationale", "constraints", "acceptance",
                  "tests", "rollback", "reversible", "limits"}
        require(set(result) == fields,
                "Результат SpecAgent содержит недопустимые поля.")
        limits = result["limits"]
        require(isinstance(limits, dict) and set(limits) == set(LIMITS)
                and all(limits[key] is False for key in LIMITS),
                "Самостоятельное решение SpecAgent не может менять границы задачи.")
        require(result["reversible"] is True,
                "Самостоятельное решение SpecAgent должно быть обратимым.")
        return {
            "kind": "decision",
            "references": _text_list(result["references"], "references"),
            "rationale": _text(result["rationale"]),
            "constraints": _text(result["constraints"]),
            "acceptance": _text_list(result["acceptance"], "acceptance"),
            "tests": _text_list(result["tests"], "tests"),
            "rollback": _text(result["rollback"]),
            "reversible": True,
            "limits": {key: False for key in LIMITS},
        }
    require(set(result) == {"kind", "reason", "questions"},
            "Результат SpecAgent содержит недопустимые поля.")
    require(result["reason"] in REASONS,
            "Вопрос владельцу допустим только при изменении границ или необратимом действии.")
    rows = result["questions"]
    require(isinstance(rows, list) and 1 <= len(rows) <= MAX_QUESTIONS,
            "Вопрос владельцу должен содержать вопросы с вариантами.")
    questions = []
    for item in rows:
        require(isinstance(item, dict)
                and set(item) == {"summary", "options", "recommendation", "continuation"},
                "Проверьте поля вопроса владельцу.")
        questions.append({
            "summary": _text(item["summary"], 1000),
            "options": _options(item["options"]),
            "recommendation": _text(item["recommendation"], 1000),
            "continuation": _text(item["continuation"], 1000),
        })
    return {"kind": "question", "reason": result["reason"], "questions": questions}


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, allow_nan=False,
                                     ensure_ascii=False).encode("utf-8")).hexdigest()


def input_version(issue, base_sha, rules):
    """Версия значимых входов задачи: содержание issue, база и правила."""
    require(isinstance(issue, dict) and positive(issue.get("id"))
            and positive(issue.get("number"))
            and isinstance(issue.get("title"), str) and isinstance(issue.get("body"), str),
            "Проверьте поля issue для версии требований.")
    require(isinstance(base_sha, str) and HEX40.fullmatch(base_sha),
            "Проверьте SHA базы для версии требований.")
    require(isinstance(rules, str) and 0 < len(rules) <= 128,
            "Проверьте версию правил SpecAgent.")
    return digest([issue["id"], issue["number"], issue["title"], issue["body"], base_sha, rules])


def rules_version(root=None):
    base = Path(ROOT if root is None else root)
    chunks = []
    for relative in RULES:
        path = base / relative
        try:
            require(not path.is_symlink() and path.is_file(),
                    "Не удалось загрузить правила SpecAgent из доверенной копии.")
            data = path.read_text(encoding="utf-8")
        except OSError as exc:
            raise Failure("Не удалось загрузить правила SpecAgent из доверенной копии.") from exc
        require(data.strip(), "Пустые правила SpecAgent в доверенной копии.")
        chunks.append([relative, digest(data)])
    return digest(chunks)


def question_id(issue, version, result):
    return digest([issue, version, result])[:32]


def marker(question):
    return f"<!-- {MARKER} {question} -->"


def empty_state(repo_id=REPO_ID):
    return {
        "schema": SCHEMA,
        "repo_id": repo_id,
        "issues": {},
        "requests": {},
        "metrics": {
            "autonomous": 0,
            "escalations": 0,
            "revisions": 0,
            "waiting_owner_seconds": 0,
            "missed_ticks": 0,
            "last_tick": None,
            "waiting": [],
            "independent": False,
            "scheduled": False,
        },
    }


def _validate_issue_record(key, row):
    require(isinstance(row, dict)
            and set(row) == {"version", "kind", "result", "attempt", "recorded_at",
                             "prompt", "delivery", "answer", "consumed"}
            and key.isdigit() and positive(int(key))
            and isinstance(row["version"], str) and HEX64.fullmatch(row["version"])
            and row["kind"] in KINDS
            and (row["attempt"] is None or isinstance(row["attempt"], str)
                 and HEX32.fullmatch(row["attempt"]))
            and nonnegative(row["recorded_at"])
            and normalize(row["result"]) == row["result"]
            and row["result"]["kind"] == row["kind"]
            and (row["prompt"] is None or isinstance(row["prompt"], dict)
                 and set(row["prompt"]) == {"status", "at"}
                 and row["prompt"]["status"] in REQUEST_STATUS
                 and nonnegative(row["prompt"]["at"]))
            and (row["delivery"] is None or isinstance(row["delivery"], dict)
                 and set(row["delivery"]) == {"status", "marker", "question_id", "at", "comment_id"}
                 and row["delivery"]["status"] in DELIVERY_STATUS
                 and isinstance(row["delivery"]["marker"], str) and MARKER in row["delivery"]["marker"]
                 and isinstance(row["delivery"]["question_id"], str)
                 and HEX32.fullmatch(row["delivery"]["question_id"])
                 and nonnegative(row["delivery"]["at"])
                 and (row["delivery"]["comment_id"] is None
                      or positive(row["delivery"]["comment_id"])))
            and (row["answer"] is None or isinstance(row["answer"], dict)
                 and set(row["answer"]) == {"author_id", "comment_id", "created_at", "body"}
                 and positive(row["answer"]["author_id"])
                 and positive(row["answer"]["comment_id"])
                 and isinstance(row["answer"]["created_at"], str)
                 and isinstance(row["answer"]["body"], str))
            and (row["consumed"] is None or isinstance(row["consumed"], dict)
                 and set(row["consumed"]) == {"attempt", "comment_id", "at"}
                 and isinstance(row["consumed"]["attempt"], str)
                 and HEX32.fullmatch(row["consumed"]["attempt"])
                 and positive(row["consumed"]["comment_id"])
                 and nonnegative(row["consumed"]["at"])),
            "Повреждён журнал SpecAgent.")


def validate_state(state):
    require(isinstance(state, dict)
            and set(state) == {"schema", "repo_id", "issues", "requests", "metrics"}
            and state["schema"] == SCHEMA and state["repo_id"] == REPO_ID
            and isinstance(state["issues"], dict) and isinstance(state["requests"], dict),
            "Повреждён журнал SpecAgent.")
    for key, row in state["issues"].items():
        _validate_issue_record(key, row)
    for key, row in state["requests"].items():
        require(key.isdigit() and positive(int(key)) and isinstance(row, dict)
                and set(row) == {"version", "base_sha", "snapshot", "status", "at"}
                and isinstance(row["version"], str) and HEX64.fullmatch(row["version"])
                and isinstance(row["base_sha"], str) and HEX40.fullmatch(row["base_sha"])
                and isinstance(row["snapshot"], str) and HEX64.fullmatch(row["snapshot"])
                and row["status"] in REQUEST_STATUS and nonnegative(row["at"]),
                "Повреждён журнал SpecAgent.")
    metrics = state["metrics"]
    require(isinstance(metrics, dict)
            and set(metrics) == {"autonomous", "escalations", "revisions",
                                 "waiting_owner_seconds", "missed_ticks",
                                 "last_tick", "waiting", "independent", "scheduled"}
            and all(nonnegative(metrics[key]) for key in
                    ("autonomous", "escalations", "revisions", "waiting_owner_seconds",
                     "missed_ticks"))
            and (metrics["last_tick"] is None or nonnegative(metrics["last_tick"]))
            and isinstance(metrics["waiting"], list)
            and all(isinstance(item, int) and positive(item) for item in metrics["waiting"])
            and type(metrics["independent"]) is bool and type(metrics["scheduled"]) is bool,
            "Повреждён журнал SpecAgent.")
    return state


@contextmanager
def trusted(root=None):
    target = Path(ROOT if root is None else root)
    previous = Path.cwd()
    if previous != target:
        os.chdir(target)
    try:
        yield target
    finally:
        if Path.cwd() != previous:
            os.chdir(previous)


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


@contextmanager
def _errors():
    try:
        yield
    except OSError:
        raise Failure("Не удалось сохранить журнал SpecAgent.") from None


def _with_store(mutate, *, root=None, retries=20, pause=0.05):
    with trusted(root):
        store = Store(SERVICE)
        for attempt in range(retries + 1):
            try:
                with store.locked() as lock:
                    state, previous = store.snapshot()
                    state = empty_state() if state is None else validate_state(state)
                    result = mutate(state)
                    if result is not False:
                        _save(store, lock, previous, state)
                    return result
            except Failure as exc:
                if "занято" not in str(exc) or attempt == retries:
                    raise
                time.sleep(pause)


def record_result(issue, version, result, *, attempt=None, now=None, root=None):
    require(positive(issue), "Проверьте номер задачи SpecAgent.")
    number = issue
    require(isinstance(version, str) and HEX64.fullmatch(version),
            "Проверьте версию входов SpecAgent.")
    require(attempt is None or isinstance(attempt, str) and HEX32.fullmatch(attempt),
            "Проверьте идентификатор попытки SpecAgent.")
    normalized = normalize(result)
    now = int(time.time()) if now is None else now
    require(nonnegative(now), "Проверьте время решения SpecAgent.")

    def mutate(state):
        key = str(issue)
        previous = state["issues"].get(key)
        if (previous and previous["version"] == version and previous["kind"] == normalized["kind"]
                and previous["result"] == normalized and previous["attempt"] == attempt):
            return dict(previous)
        changed = previous is not None
        if changed:
            state["metrics"]["revisions"] += 1
        if normalized["kind"] == "question":
            state["metrics"]["escalations"] += 1
            qid = question_id(issue, version, normalized)
            delivery = None
        else:
            state["metrics"]["autonomous"] += 1
            qid = None
            delivery = None
        prompt = previous["prompt"] if previous and previous["version"] == version else None
        row = {
            "version": version,
            "kind": normalized["kind"],
            "result": normalized,
            "attempt": attempt,
            "recorded_at": now,
            "prompt": prompt,
            "delivery": delivery,
            "answer": None,
            "consumed": None,
        }
        if normalized["kind"] == "question":
            row["delivery"] = {
                "status": "prepared",
                "marker": marker(qid),
                "question_id": qid,
                "at": now,
                "comment_id": None,
            }
        state["issues"][key] = row
        return dict(row)

    return _with_store(mutate, root=root)


def get(issue, root=None):
    require(positive(issue), "Проверьте номер задачи SpecAgent.")
    return load_state(root)["issues"].get(str(issue))


def request(issue, root=None):
    require(positive(issue), "Проверьте номер задачи SpecAgent.")
    return load_state(root)["requests"].get(str(issue))


def begin_prompt(issue, version, base_sha, snapshot, now=None, root=None):
    require(positive(issue), "Проверьте номер задачи SpecAgent.")
    number = issue
    require(number and isinstance(version, str) and HEX64.fullmatch(version)
            and isinstance(base_sha, str) and HEX40.fullmatch(base_sha)
            and isinstance(snapshot, str) and HEX64.fullmatch(snapshot),
            "Проверьте параметры поручения SpecAgent.")
    now = int(time.time()) if now is None else now
    require(nonnegative(now), "Проверьте время поручения SpecAgent.")

    def mutate(state):
        key = str(number)
        current = state["requests"].get(key)
        if current and current["version"] == version and current["status"] != "sending":
            return dict(current)
        row = {"version": version, "base_sha": base_sha, "snapshot": snapshot,
               "status": "sending", "at": now}
        state["requests"][key] = row
        return dict(row)

    return _with_store(mutate, root=root)


def finish_prompt(issue, version, status, now=None, root=None):
    require(status in ("sent", "uncertain"), "Проверьте состояние доставки SpecAgent.")
    now = int(time.time()) if now is None else now

    require(positive(issue), "Проверьте номер задачи SpecAgent.")

    def mutate(state):
        key = str(issue)
        row = state["requests"].get(key)
        if not row or row["version"] != version:
            return None
        require(row["status"] == "sending", "Сверьте доставку поручения SpecAgent.")
        row["status"] = status
        row["at"] = now
        return dict(row)

    return _with_store(mutate, root=root)


def begin_delivery(issue, version, now=None, root=None):
    require(positive(issue), "Проверьте вопрос SpecAgent.")
    number = issue
    now = int(time.time()) if now is None else now
    require(nonnegative(now), "Проверьте вопрос SpecAgent.")

    def mutate(state):
        key = str(number)
        row = state["issues"].get(key)
        require(row and row["version"] == version and row["kind"] == "question",
                "Нет актуального вопроса SpecAgent.")
        delivery = row["delivery"]
        if delivery["status"] == "prepared":
            delivery["status"] = "sending"
            delivery["at"] = now
        return dict(delivery)

    return _with_store(mutate, root=root)


def confirm_delivery(issue, version, comment_id, sent_at=None, now=None, root=None):
    require(positive(issue) and positive(comment_id),
            "Проверьте подтверждение доставки вопроса SpecAgent.")
    number = issue
    now = int(time.time()) if now is None else now
    require(nonnegative(now), "Проверьте подтверждение доставки вопроса SpecAgent.")
    sent_at = now if sent_at is None else sent_at
    require(nonnegative(sent_at), "Проверьте время доставки вопроса SpecAgent.")

    def mutate(state):
        key = str(number)
        row = state["issues"].get(key)
        require(row and row["version"] == version and row["kind"] == "question",
                "Нет актуального вопроса SpecAgent.")
        delivery = row["delivery"]
        require(delivery["status"] in ("prepared", "sending", "uncertain"),
                "Сверьте доставку вопроса SpecAgent.")
        delivery.update(status="sent", comment_id=comment_id, at=sent_at)
        return dict(delivery)

    return _with_store(mutate, root=root)


def mark_delivery_uncertain(issue, version, now=None, root=None):
    require(positive(issue), "Проверьте вопрос SpecAgent.")
    number = issue
    now = int(time.time()) if now is None else now

    def mutate(state):
        key = str(number)
        row = state["issues"].get(key)
        require(row and row["version"] == version and row["kind"] == "question",
                "Нет актуального вопроса SpecAgent.")
        delivery = row["delivery"]
        expect = delivery["status"] in ("sending", "uncertain")
        if expect:
            delivery["status"] = "uncertain"
            delivery["at"] = now
        return dict(delivery)

    return _with_store(mutate, root=root)


def delivery_for(issue, version, root=None):
    row = get(issue, root)
    if not row or row["version"] != version or row["kind"] != "question":
        return None
    return row["delivery"]


def find_marker(comments, marker_text):
    require(isinstance(comments, list), "Неполные данные обсуждения для сверки вопроса.")
    matches = [item for item in comments
               if isinstance(item, dict) and isinstance(item.get("body"), str)
               and marker_text in item["body"]]
    require(len(matches) <= 1, "Несколько комментариев с одним вопросом. Сверьте обсуждение.")
    return matches[0] if matches else None


def answer_candidate(record, comments, owner_id, *, version=None):
    """Находит последний ответ владельца после доставленного вопроса."""
    if not record or record["kind"] != "question" or version is not None and record["version"] != version:
        return None
    delivery = record["delivery"]
    if not delivery or delivery["status"] != "sent" or delivery["comment_id"] is None:
        return None
    candidates = []
    for item in comments or []:
        if not isinstance(item, dict):
            continue
        body = item.get("body")
        user = item.get("user") or {}
        created = item.get("created_at")
        comment_id = item.get("id")
        if (not isinstance(body, str) or delivery["marker"] in body
                or not positive(comment_id) or comment_id == delivery["comment_id"]
                or user.get("id") != owner_id or user.get("type") != "User"
                or str(user.get("login", "")).lower().endswith("[bot]")):
            continue
        try:
            at = int(datetime.strptime(created, "%Y-%m-%dT%H:%M:%SZ")
                     .replace(tzinfo=timezone.utc).timestamp())
        except (TypeError, ValueError):
            continue
        if at < delivery["at"] - 5:
            continue
        candidates.append((at, comment_id, item))
    if not candidates:
        return None
    candidates.sort(key=lambda row: (row[0], row[1]))
    return candidates[-1][2]


def accept_answer(issue, version, comment, owner_id=OWNER_ID, now=None, root=None):
    require(positive(issue), "Проверьте ответ владельца SpecAgent.")
    number = issue
    now = int(time.time()) if now is None else now
    require(nonnegative(now), "Проверьте ответ владельца SpecAgent.")
    require(isinstance(comment, dict) and positive(comment.get("id"))
            and isinstance(comment.get("body"), str) and comment["body"].strip(),
            "Проверьте ответ владельца.")
    user = comment.get("user") or {}
    require(user.get("id") == owner_id and user.get("type") == "User"
            and not str(user.get("login", "")).lower().endswith("[bot]"),
            "Ответ владельца должен быть оставлен владельцем по числовому ID.")
    created = comment.get("created_at")
    try:
        answer_at = int(datetime.strptime(created, "%Y-%m-%dT%H:%M:%SZ")
                        .replace(tzinfo=timezone.utc).timestamp())
    except (TypeError, ValueError):
        raise Failure("Проверьте время ответа владельца.") from None

    def mutate(state):
        key = str(number)
        row = state["issues"].get(key)
        if not row or row["version"] != version or row["kind"] != "question":
            return None
        delivery = row["delivery"]
        if not delivery or delivery["status"] != "sent" or delivery["comment_id"] is None:
            return None
        if comment["id"] <= delivery["comment_id"] or answer_at < delivery["at"] - 5:
            return None
        if row["answer"] is not None:
            return dict(row["answer"])
        row["answer"] = {
            "author_id": owner_id,
            "comment_id": comment["id"],
            "created_at": created,
            "body": comment["body"].strip(),
        }
        return dict(row["answer"])

    return _with_store(mutate, root=root)


def consume(issue, version, attempt, now=None, root=None):
    require(positive(issue), "Проверьте параметры продолжения SpecAgent.")
    number = issue
    require(isinstance(version, str) and HEX64.fullmatch(version)
            and isinstance(attempt, str) and HEX32.fullmatch(attempt),
            "Проверьте параметры продолжения SpecAgent.")
    now = int(time.time()) if now is None else now

    def mutate(state):
        key = str(number)
        row = state["issues"].get(key)
        require(row and row["version"] == version and row["kind"] == "question",
                "Нет действующего решения SpecAgent.")
        require(row["answer"] is not None, "Нет подтверждённого ответа владельца.")
        consumed = row["consumed"]
        if consumed is not None:
            require(consumed["attempt"] == attempt, "Ответ уже передан другой попытке.")
            return dict(consumed)
        row["consumed"] = {"attempt": attempt,
                           "comment_id": row["answer"]["comment_id"], "at": now}
        return dict(row["consumed"])

    return _with_store(mutate, root=root)


def status(issue, version, root=None):
    """Публичное состояние входа: request, ready, waiting-owner или conflict."""
    require(positive(issue), "Проверьте номер задачи SpecAgent.")
    state = load_state(root)
    key = str(issue)
    row = state["issues"].get(key)
    if row is None or row["version"] != version:
        request = state["requests"].get(key)
        if request and request["version"] == version:
            if request["status"] in ("sending", "uncertain"):
                return "reconcile-prompt"
            return "waiting-result"
        return "request"
    if row["kind"] in ("ready", "decision"):
        return "ready"
    if row["answer"] is not None and row["version"] == version:
        return "ready"
    delivery = row["delivery"]
    if delivery["status"] == "uncertain":
        return "reconcile-delivery"
    return "waiting-owner"


def ensure_delivery(api, repo, issue, version, now=None, root=None):
    """Доставляет вопрос владельцу один раз и сверяет неизвестный результат."""
    require(positive(issue), "Проверьте вопрос SpecAgent.")
    number = issue
    now = int(time.time()) if now is None else now
    row = get(number, root)
    require(row and row["version"] == version and row["kind"] == "question",
            "Нет актуального вопроса SpecAgent.")
    delivery = row["delivery"]
    if delivery["status"] == "sent":
        return delivery
    if delivery["status"] == "prepared":
        delivery = begin_delivery(number, version, now, root=root)
        try:
            comment = api.send(
                "POST", f"/repos/{repo}/issues/{number}/comments",
                {"body": question_text(number, row)}, expected=201)
            require(isinstance(comment, dict) and positive(comment.get("id")),
                    "GitHub не подтвердил доставку вопроса владельцу.")
            sent_at = now
            created = comment.get("created_at")
            if isinstance(created, str):
                try:
                    sent_at = int(datetime.strptime(created, "%Y-%m-%dT%H:%M:%SZ")
                                  .replace(tzinfo=timezone.utc).timestamp())
                except ValueError:
                    pass
            return confirm_delivery(number, version, comment["id"], sent_at, now, root=root)
        except (Failure, OSError, KeyError, TypeError, ValueError):
            mark_delivery_uncertain(number, version, now, root=root)
            raise Failure("Результат доставки вопроса неизвестен. Сверьте issue до повтора.") from None
    # sending/uncertain: только сверка существующего комментария, без нового POST.
    comments = api.pages(f"/repos/{repo}/issues/{number}/comments")
    found = find_marker(comments, delivery["marker"])
    if not found:
        raise Failure("Результат доставки вопроса неизвестен. Сверьте issue до повтора.")
    sent_at = now
    created = found.get("created_at")
    if isinstance(created, str):
        try:
            sent_at = int(datetime.strptime(created, "%Y-%m-%dT%H:%M:%SZ")
                          .replace(tzinfo=timezone.utc).timestamp())
        except ValueError:
            pass
    return confirm_delivery(number, version, found["id"], sent_at, now, root=root)


def handoff(record):
    """Краткий проект OpenSpec для DevAgent без ключей и права публикации."""
    require(record and record["kind"] in KINDS, "Нет решения SpecAgent для передачи.")
    result = record["result"]
    if record["kind"] == "ready":
        return ("SpecAgent подтвердил полноту требований: "
                + "; ".join(result["references"]) + ".")
    if record["kind"] == "decision":
        return ("Решение SpecAgent (проект OpenSpec): источники: "
                + "; ".join(result["references"])
                + "; обоснование: " + result["rationale"]
                + "; ограничения: " + result["constraints"]
                + "; критерии: " + "; ".join(result["acceptance"])
                + "; проверки: " + "; ".join(result["tests"])
                + "; откат: " + result["rollback"]
                + "; границы задачи не меняются, решение обратимо.")
    if record["answer"] is None:
        return ""
    return ("Ответ владельца по вопросу SpecAgent: " + record["answer"]["body"]
            + ". Обнови OpenSpec и критерии задачи с учётом ответа, "
              "затем продолжай реализацию в этой попытке один раз.")


def public_waiting(root=None):
    state = load_state(root)
    rows = []
    for key in waiting_issues(root):
        row = state["issues"][str(key)]
        result = row["result"]
        continuation = "; ".join(item["continuation"] for item in result["questions"])
        rows.append({"issue": int(key), "reason": result["reason"],
                     "question_version": row["delivery"]["question_id"],
                     "continuation": continuation})
    return rows


def waiting_issues(root=None):
    state = load_state(root)
    return sorted(int(key) for key, row in state["issues"].items()
                  if row["kind"] == "question" and row["answer"] is None)


def pending_question(issue, attempt=None, root=None):
    row = get(issue, root)
    if not row or row["kind"] != "question":
        return None
    if attempt is not None and row["attempt"] not in (None, attempt):
        return None
    if row["answer"] is not None:
        return None
    return row


def question_text(issue, record):
    require(positive(issue) and record and record["kind"] == "question" and record["delivery"],
            "Нет вопроса SpecAgent для доставки.")
    result = record["result"]
    lines = [
        f"SpecAgent: требуется решение владельца по задаче #{issue}.",
        f"Причина эскалации: {result['reason']}.",
        "",
    ]
    for number, item in enumerate(result["questions"], 1):
        lines.append(f"{number}. {item['summary']}")
        for option in item["options"]:
            lines.append(f"   - {option['label']}: {option['effect']}")
        lines.append(f"   Рекомендация: {item['recommendation']}")
        lines.append(f"   Условие продолжения: {item['continuation']}")
    lines += [
        "",
        f"Ответьте комментарием в этом issue. Версия вопроса: {record['delivery']['question_id']}.",
        record["delivery"]["marker"],
    ]
    return "\n".join(lines)


def observe_tick(now, *, waiting=(), independent=False, scheduled=False, root=None):
    require(all(positive(item) for item in waiting) and nonnegative(now),
            "Проверьте время такта SpecAgent.")
    waiting = sorted(set(waiting))

    def mutate(state):
        metrics = state["metrics"]
        last = metrics["last_tick"]
        previous_waiting = bool(metrics["waiting"])
        previous_independent = metrics["independent"]
        previous_scheduled = metrics["scheduled"]
        if last is not None and previous_waiting and previous_independent and not previous_scheduled:
            metrics["waiting_owner_seconds"] += max(0, now - last)
        if waiting and independent and not scheduled:
            metrics["missed_ticks"] += 1
        metrics.update(last_tick=now, waiting=list(waiting),
                       independent=bool(independent), scheduled=bool(scheduled))
        return dict(metrics)

    return _with_store(mutate, root=root)


def report(state=None, root=None):
    metrics = load_state(root)["metrics"] if state is None else state["metrics"]
    total = metrics["autonomous"] + metrics["escalations"]
    return {
        "autonomous": metrics["autonomous"],
        "escalations": metrics["escalations"],
        "revisions": metrics["revisions"],
        "autonomous_share": round(metrics["autonomous"] / total, 4) if total else 0.0,
        "waiting_owner_seconds": metrics["waiting_owner_seconds"],
        "missed_ticks": metrics["missed_ticks"],
    }
