"""Одна ручная операция над issue и сверка по сохранённому намерению."""

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import subprocess
from urllib.parse import quote

import agent_workflows as flow
import backlog_selection
from gh_issues import actor, inspect_issue, label_names, number, require, text
from local_config import Failure, Store


TYPES = ("bug", "documentation", "enhancement", "refactoring", "architecture")
AREAS = (
    "area:autodev", "area:github", "area:handbook", "area:backlog",
    "area:release", "area:telegram", "area:tooling", "area:site",
)
PRIORITIES = ("priority:P0", "priority:P1", "priority:P2", "priority:P3")
SERVICE_LABELS = ("agent:maintenance",)
STATUS_LABELS = (
    "status:blocked", "status:waiting-owner", "status:needs-spec",
    "status:in-progress", "status:review",
)
RELEASE_STAGES = ("v0.1.0", "v0.2.0")
GROUPS = {"type": TYPES, "area": AREAS, "priority": PRIORITIES}
MANAGED_LABELS = frozenset(TYPES + AREAS + PRIORITIES)
CATALOG = frozenset(MANAGED_LABELS | set(SERVICE_LABELS) | set(STATUS_LABELS))
LABELS = set(MANAGED_LABELS) | set(SERVICE_LABELS)
COLORS = {
    "area:autodev": "7057FF", "area:github": "0969DA", "area:handbook": "16823D",
    "area:backlog": "F9DB65", "area:release": "E87817", "area:telegram": "54C7EC",
    "area:tooling": "CFD8DC", "area:site": "89583B",
    "refactoring": "C5A3FF", "architecture": "F3BC4B",
    "priority:P0": "B60205", "priority:P1": "F98127", "priority:P2": "F9DB65",
    "priority:P3": "E4E9ED",
    "status:blocked": "991B1B", "status:waiting-owner": "F4BA61",
    "status:needs-spec": "D4C5F9", "status:in-progress": "0969DA", "status:review": "0E8A76",
}
_MANAGED = {name.lower(): name for name in MANAGED_LABELS}
_CATALOG = {name.lower(): name for name in CATALOG}
KEEP = object()
UNKNOWN = "Результат не подтверждён. Сверьте GitHub и повторите тот же ввод только для чтения."


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, allow_nan=False).encode()).hexdigest()


def request(api, data):
    common = {"issue", "source", "snapshot", "cleared", "operation", "request_id"}
    require(data["source"] == "chat" and data["cleared"] is True
            and flow.hex_id(data["snapshot"], 64) and flow.hex_id(data["request_id"], 32),
            "Нужны поручение владельца, проверка обсуждений, снимок и уникальный request_id.")
    path = f"/repos/{api.repo}/issues/{number(data['issue'])}"
    op = data["operation"]
    fields = data.keys() - common
    if op in ("add-label", "remove-label"):
        require(fields == {"label"} and data["label"] in LABELS,
                "Выберите разрешённую метку из справочника. Проверьте справочник GitHub.")
        if op == "add-label":
            return "POST", path + "/labels", {"labels": [data["label"]]}, 200
        return "DELETE", path + "/labels/" + quote(data["label"]), None, 200
    if op == "comment":
        require(fields == {"body"})
        body = text(data["body"])
        require(len(body) <= 65000 and "\0" not in body and "\r" not in body and not re.search(
            r"(?im)^\s*/ai-tool(?:chain)?\b|<!--\s*issue-request:", body),
            "Уберите команды управления и служебные маркеры из комментария.")
        marker = f"<!-- issue-request:{data['request_id']} -->"
        return "POST", path + "/comments", {"body": f"{body}\n\n{marker}"}, 201
    if op == "edit":
        require(fields and fields <= {"title", "body"})
        payload = {key: text(data[key]) for key in fields}
        require(all("\0" not in v and "\r" not in v and len(v) <= 65536 for v in payload.values())
                and re.fullmatch(r"[^\r\n]{1,256}", payload.get("title", "-")))
    elif op == "close":
        require(fields == {"reason"} and data["reason"] in ("completed", "not_planned"),
                "Укажите причину закрытия: completed или not_planned.")
        payload = {"state": "closed", "state_reason": data["reason"]}
    else:
        require(op == "reopen" and not fields, "Проверьте операцию и её поля.")
        payload = {"state": "open", "state_reason": "reopened"}
    return "PATCH", path, payload, 200


def observed(api, data, view, payload):
    issue = view["issue"]
    op = data["operation"]
    if op == "comment":
        bot = api.bots["develop"]
        matches = [c for c in view["comments"] if c["body"] == payload["body"]
                   and actor(c["user"]) == (bot["id"], bot["login"], "Bot")]
        require(len(matches) <= 1, UNKNOWN)
        return matches[0]["id"] if matches else None
    if op in ("add-label", "remove-label"):
        return (data["label"] in label_names(issue["labels"])) == (op == "add-label")
    return all(issue.get(k) == v for k, v in payload.items())


def classification_data(data, *, plan):
    if plan:
        allowed = {"issue", "operation", "labels"} | ({"milestone"} if "milestone" in data else set())
        require(set(data) == allowed,
                "Для плана передайте issue, operation, labels и при необходимости milestone.")
    else:
        common = {"issue", "source", "snapshot", "cleared", "operation", "request_id"}
        require("labels" in data and common <= data.keys() <= common | {"labels", "milestone"}
                and "issue" in data,
                "Передайте классификацию вместе с общими полями операции.")
        require(data["source"] == "chat" and data["cleared"] is True
                and flow.hex_id(data["snapshot"], 64) and flow.hex_id(data["request_id"], 32),
                "Нужны поручение владельца, проверка обсуждений, снимок и уникальный request_id.")
    labels = data["labels"]
    require(isinstance(labels, list) and all(
        isinstance(name, str) and name and name == name.strip() for name in labels),
        "Передайте метки классификации списком непустых строк.")
    milestone = data["milestone"] if "milestone" in data else KEEP
    require(milestone is KEEP or milestone is None
            or isinstance(milestone, str) and bool(milestone.strip()),
            "Укажите этап выпуска строкой, null или не передавайте milestone.")
    return labels, milestone


def validate_desired(labels, milestone):
    duplicates = sorted({name for name in labels if labels.count(name) > 1})
    require(not duplicates, "Уберите повторяющиеся метки классификации.")
    invalid = sorted({name for name in labels if name not in MANAGED_LABELS})
    require(not invalid, "Выберите только метки классификации; status:* и agent:* не изменяются.")
    for group, members in GROUPS.items():
        present = sorted(name for name in labels if name in members)
        require(len(present) <= 1, f"В категории {group} допустима одна метка.")
    if milestone is not KEEP and milestone is not None:
        require(milestone in RELEASE_STAGES, "Выберите согласованный этап выпуска.")


def proposal_classification(labels, milestone):
    """Проверяет классификацию новой задачи без обращения к GitHub и доски."""
    require(isinstance(labels, list) and all(
        isinstance(name, str) and name and name == name.strip() for name in labels),
        "Передайте метки классификации списком непустых строк.")
    duplicates = sorted({name for name in labels if labels.count(name) > 1})
    require(not duplicates, "Уберите повторяющиеся метки классификации.")
    invalid = sorted({name for name in labels if name not in MANAGED_LABELS})
    require(not invalid, "Выберите только метки классификации; status:* и agent:* не изменяются.")
    selected = {}
    for group, members in GROUPS.items():
        present = sorted(name for name in labels if name in members)
        require(len(present) == 1, f"Выберите одну метку категории {group}.")
        selected[group] = present[0]
    require(isinstance(milestone, str) and milestone in RELEASE_STAGES,
            "Выберите согласованный этап выпуска.")
    return {
        "labels": sorted(labels), "type": selected["type"], "area": selected["area"],
        "priority": selected["priority"], "milestone": milestone,
        "priority_source": "proposal",
    }


def board_priority(api, issue_number, issue_id=None):
    """Читает принятую опубликованную доску; локальные черновики не используются."""
    if not flow.BACKLOG_ACCEPTED:
        return {"accepted": False, "card": False, "priority": None, "source": None,
                "error": False, "conflict": False}
    try:
        _, cards = backlog_selection.snapshot(api)
        row = cards.get(issue_number)
        if row is None:
            return {"accepted": True, "card": False, "priority": None, "source": None,
                    "error": False, "conflict": False}
        card_id, meta = row
        if issue_id is not None and card_id != issue_id:
            return {"accepted": True, "card": True, "priority": None, "source": "board",
                    "error": True, "conflict": False}
        order = backlog_selection.rank(meta)
        if order is None:
            return {"accepted": True, "card": True, "priority": None, "source": "board",
                    "error": False, "conflict": True}
        priority = f"priority:{order[0]}"
        require(priority in PRIORITIES, "Неизвестный приоритет принятой доски.")
    except (Failure, ValueError, KeyError, TypeError, AttributeError, OSError,
            subprocess.SubprocessError):
        return {"accepted": True, "card": False, "priority": None, "source": None,
                "error": True, "conflict": False}
    return {"accepted": True, "card": True, "priority": priority, "source": "board",
            "error": False, "conflict": False}


def milestones(api):
    rows = api.pages(f"/repos/{api.repo}/milestones?state=open")
    require(isinstance(rows, list), "Неполная выдача этапов выпуска GitHub.")
    result = {}
    for item in rows:
        require(isinstance(item, dict), "Неполные данные этапов выпуска GitHub.")
        n = number(item["number"])
        title = text(item["title"])
        require(title not in result and n not in result.values()
                and item.get("state", "open") == "open",
                "Неполные данные этапов выпуска GitHub.")
        result[title] = n
    return result


def issue_milestone(issue):
    value = issue.get("milestone")
    if value is None:
        return None, None
    require(isinstance(value, dict), "Неполные данные этапа выпуска issue.")
    return text(value["title"]), number(value["number"])


def group_conflicts(names):
    result = []
    for group, members in GROUPS.items():
        present = sorted(set(name for name in names if name in members))
        if len(present) > 1:
            result.append(f"{group}: {', '.join(present)}")
    return result


def plan_result(view, labels, milestone_spec, available, active_issue, board=None):
    issue = view["issue"]
    raw = [text(label["name"]) for label in issue["labels"]]
    current_managed = sorted({_MANAGED[name.lower()] for name in raw if name.lower() in _MANAGED})
    foreign = sorted(name for name in raw if name.lower() not in _MANAGED)
    unknown_current = sorted(name for name in raw if name.lower() not in _CATALOG)
    current_title, current_number = issue_milestone(issue)
    current_conflicts = group_conflicts(current_managed)
    desired_managed = sorted(set(name for name in labels if name in MANAGED_LABELS))
    duplicates = sorted({name for name in labels if labels.count(name) > 1})
    unknown_desired = sorted({name for name in labels if name not in MANAGED_LABELS})
    board = board or {"accepted": False, "card": False, "priority": None, "source": None,
                      "error": False, "conflict": False}
    card_priority = bool(board.get("card") and board.get("priority")
                         and not board.get("error") and not board.get("conflict"))
    if card_priority:
        desired_managed = sorted(
            [name for name in desired_managed if name not in PRIORITIES] + [board["priority"]])
    explicit = sorted(name for name in desired_managed if name in PRIORITIES)
    if card_priority:
        priority_source = "board"
        priority = board["priority"]
    elif explicit:
        priority_source = "proposal"
        priority = explicit[0]
    else:
        priority_source = "missing"
        priority = None
    desired_conflicts = group_conflicts(desired_managed)
    unknown_current_stage = current_title if current_title is not None and current_title not in RELEASE_STAGES else None
    unknown_milestones = []
    unavailable_milestones = []
    if milestone_spec is KEEP:
        target_title, target_number = current_title, current_number
        milestone_changed = False
    elif milestone_spec is None:
        target_title, target_number = None, None
        milestone_changed = (current_title, current_number) != (None, None)
    else:
        target_title = milestone_spec
        target_number = available.get(milestone_spec)
        if milestone_spec not in RELEASE_STAGES:
            unknown_milestones.append(milestone_spec)
        elif target_number is None:
            unavailable_milestones.append(milestone_spec)
        milestone_changed = (target_title, target_number) != (current_title, current_number)
    add = sorted(set(desired_managed) - set(current_managed))
    remove = sorted(set(current_managed) - set(desired_managed))
    keep = sorted(set(current_managed) & set(desired_managed))
    admission = view["admission"]
    paused = admission["paused"]
    pause_blocks = bool(paused or (admission["pause_at"] and not admission["fresh_resume"]))
    blockers = []
    if view["issue"]["state"] != "open":
        blockers.append("closed")
    if active_issue:
        blockers.append("active")
    if pause_blocks:
        blockers.append("paused")
    if board.get("error"):
        blockers.append("board-error")
    if board.get("conflict"):
        blockers.append("priority-conflict")
    if duplicates:
        blockers.append("duplicate-labels")
    if desired_conflicts or current_conflicts:
        blockers.append("label-conflict")
    if unknown_desired:
        blockers.append("unknown-label")
    if priority is None and not board.get("error") and not board.get("conflict"):
        blockers.append("missing-priority")
    if not any(name in TYPES for name in desired_managed):
        blockers.append("missing-type")
    if not any(name in AREAS for name in desired_managed):
        blockers.append("missing-area")
    if milestone_spec not in RELEASE_STAGES:
        blockers.append("missing-stage")
    if unknown_milestones:
        blockers.append("unknown-stage")
    if unavailable_milestones:
        blockers.append("unavailable-stage")
    if unknown_current_stage and milestone_spec is KEEP:
        blockers.append("unknown-stage")
    no_changes = (not add and not remove and not milestone_changed
                  and not blockers)
    classification = {
        "type": next((name for name in desired_managed if name in TYPES), None),
        "area": next((name for name in desired_managed if name in AREAS), None),
        "priority": priority, "milestone": target_title,
        "priority_source": priority_source,
    }
    return {
        "issue": number(issue["number"]),
        "operation": "plan-classification",
        "status": "blocked" if blockers else "planned",
        "current": {"labels": sorted(raw), "milestone": current_title},
        "desired": {"labels": sorted(desired_managed), "milestone": target_title},
        "labels": {"add": add, "remove": remove, "keep": keep},
        "milestone": {
            "current": current_title, "desired": target_title,
            "number": target_number, "changed": milestone_changed,
        },
        "classification": classification,
        "priority": {
            "label": priority, "source": priority_source,
            "card": bool(board.get("card")), "accepted": bool(board.get("accepted")),
        },
        "preserved": foreign,
        "unknown_labels": {"desired": unknown_desired, "current": unknown_current},
        "unknown_stage": unknown_current_stage,
        "unknown_milestones": unknown_milestones,
        "unavailable_milestones": unavailable_milestones,
        "conflicts": {"current": current_conflicts, "desired": desired_conflicts},
        "duplicates": duplicates,
        "no_changes": no_changes,
        "paused": paused,
        "active": bool(active_issue),
        "snapshot": view["snapshot"],
        "blockers": blockers,
    }


def observed_classification(view, target):
    issue = view["issue"]
    names = [text(label["name"]) for label in issue["labels"]]
    lowered = [name.lower() for name in names]
    if len(set(lowered)) != len(lowered):
        return False
    if set(lowered) != {name.lower() for name in target["labels"]}:
        return False
    value = issue.get("milestone")
    if target["milestone_number"] is None and target["milestone_title"] is None:
        return value is None
    return (isinstance(value, dict) and value.get("number") == target["milestone_number"]
            and value.get("title") == target["milestone_title"])


def classification_result(data, key, snapshot, summary):
    return {
        "issue": data["issue"], "operation": "classify", "request_id": key,
        "snapshot": snapshot, "status": "observed", "changed": summary["changed"],
        "labels": summary["labels"], "milestone": summary["milestone"],
        "classification": summary.get("classification"),
    }


def plan_classification(api, data):
    labels, milestone = classification_data(data, plan=True)
    require(Path(".git").is_dir() and not Path(".git").is_symlink(),
            "Используйте доверенную основную копию с журналами очередей.")
    primary, maintenance = flow.dispatch(flow.PRIMARY), flow.dispatch(flow.MAINTENANCE)
    with primary.locked(), maintenance.locked():
        flow.check_journals()
        flow.clean_main(api)
        held = []
        active = [flow.read_state(s, api.repo_id, suspended=held)[0]
                  for s in (primary, maintenance)]
        active.extend(row["attempt"] for row in held)
        view = inspect_issue(api, data, allow_closed=True)
        active_issue = any(row and row["issue"] == data["issue"] for row in active)
        board = board_priority(api, data["issue"], view["issue"]["id"])
        return plan_result(view, labels, milestone, milestones(api), active_issue, board)


def classify(api, data):
    labels, milestone_spec = classification_data(data, plan=False)
    validate_desired(labels, milestone_spec)
    require(Path(".git").is_dir() and not Path(".git").is_symlink(),
            "Используйте доверенную основную копию с журналами очередей.")
    primary, maintenance = flow.dispatch(flow.PRIMARY), flow.dispatch(flow.MAINTENANCE)
    store = Store(f"github-issue-{api.repo_id}-{data['issue']}")
    with primary.locked(), maintenance.locked(), store.locked() as lock:
        flow.check_journals()
        held = []
        active_rows = [flow.read_state(s, api.repo_id, suspended=held)[0]
                       for s in (primary, maintenance)]
        active_rows.extend(row["attempt"] for row in held)
        active_issue = any(row and row["issue"] == data["issue"] for row in active_rows)
        flow.clean_main(api)
        history, previous = store.snapshot()
        if previous is None:
            history = {}
        require(isinstance(history, dict) and (history or previous is None), UNKNOWN)
        key = data["request_id"]
        row = history.get(key)
        view = inspect_issue(api, data, allow_closed=True)
        issue = view["issue"]
        if key in history:
            require(row["hash"] == digest(data) and row["issue_id"] == issue["id"]
                    and row["bot"] == api.bots["develop"]["id"],
                    "Запрос изменился. Для сверки передайте исходные поля.")
            if "result" in row:
                return row["result"]
            effect = observed_classification(view, row["target"])
            require(view["issue"]["id"] == row["issue_id"] and effect, UNKNOWN)
            result = classification_result(data, key, view["snapshot"], row["summary"])
            saved, previous = store.snapshot()
            require(saved == history, UNKNOWN)
            row.update(result=result, finished=datetime.now(timezone.utc).isoformat())
            flow.save(store, lock, previous, history)
            return result
        require(all("result" in old for old in history.values()), UNKNOWN)
        require(issue["state"] == "open", "Закрытая задача не меняется классификацией.")
        require(not active_issue, "Для активной выдачи допустим только комментарий.")
        admission = view["admission"]
        require(not admission["paused"] and (not admission["pause_at"] or admission["fresh_resume"])
                and view["snapshot"] == data["snapshot"],
                "Проверьте паузу, актуальные обсуждения и права участников.")
        board = board_priority(api, data["issue"], issue["id"])
        plan = plan_result(view, labels, milestone_spec, milestones(api), active_issue, board)
        require(not plan["blockers"], "Классификация конфликтует с метками, этапом, паузой или выдачей.")
        require(inspect_issue(api, data, allow_closed=True)["snapshot"] == view["snapshot"],
                "Обсуждения или права изменились. Получите новый снимок.")
        raw = [text(label["name"]) for label in issue["labels"]]
        foreign = sorted(name for name in raw if name.lower() not in _MANAGED)
        target_labels = sorted(set(foreign) | set(plan["desired"]["labels"]))
        target = {
            "labels": target_labels,
            "milestone_title": plan["milestone"]["desired"],
            "milestone_number": plan["milestone"]["number"],
        }
        payload = {}
        if plan["labels"]["add"] or plan["labels"]["remove"]:
            payload["labels"] = target_labels
        if plan["milestone"]["changed"]:
            payload["milestone"] = target["milestone_number"]
        summary = {
            "changed": bool(payload),
            "labels": {"add": plan["labels"]["add"], "remove": plan["labels"]["remove"]},
            "milestone": {"current": plan["milestone"]["current"],
                          "desired": plan["milestone"]["desired"]},
            "classification": plan["classification"],
        }
        row = history[key] = {
            "issue_id": issue["id"], "repo_id": api.repo_id, "bot": api.bots["develop"]["id"],
            "hash": digest(data), "operation": "classify", "snapshot": view["snapshot"],
            "started": datetime.now(timezone.utc).isoformat(),
            "target": target, "summary": summary,
        }
        if not payload:
            result = classification_result(data, key, view["snapshot"], summary)
            row.update(result=result, finished=datetime.now(timezone.utc).isoformat())
            flow.save(store, lock, previous, history)
            return result
        flow.save(store, lock, previous, history)
        path = f"/repos/{api.repo}/issues/{number(data['issue'])}"
        try:
            api.send("PATCH", path, payload, expected=200)
        except Failure:
            # Даже после таймаута GitHub мог применить изменение.
            pass
        view = inspect_issue(api, data, allow_closed=True)
        effect = observed_classification(view, target)
        require(view["issue"]["id"] == row["issue_id"] and effect, UNKNOWN)
        result = classification_result(data, key, view["snapshot"], summary)
        saved, previous = store.snapshot()
        require(saved == history, UNKNOWN)
        row.update(result=result, finished=datetime.now(timezone.utc).isoformat())
        flow.save(store, lock, previous, history)
        return result


def manage(api, data):
    if data.get("operation") == "plan-classification":
        return plan_classification(api, data)
    if data.get("operation") == "classify":
        return classify(api, data)
    method, path, payload, status = request(api, data)
    require(Path(".git").is_dir() and not Path(".git").is_symlink(),
            "Используйте доверенную основную копию с журналами очередей.")
    primary, maintenance = flow.dispatch(flow.PRIMARY), flow.dispatch(flow.MAINTENANCE)
    store = Store(f"github-issue-{api.repo_id}-{data['issue']}")
    with primary.locked(), maintenance.locked(), store.locked() as lock:
        flow.check_journals()
        held = []
        active = [flow.read_state(s, api.repo_id, suspended=held)[0] for s in (primary, maintenance)]
        active.extend(row["attempt"] for row in held)
        flow.clean_main(api)
        history, previous = store.snapshot()
        if previous is None:
            history = {}
        require(isinstance(history, dict) and (history or previous is None), UNKNOWN)
        key = data["request_id"]
        row = history.get(key)
        view = inspect_issue(api, data, allow_closed=True)
        issue = view["issue"]
        if key in history:
            require(row["hash"] == digest(data) and row["issue_id"] == issue["id"]
                    and row["bot"] == api.bots["develop"]["id"],
                    "Запрос изменился. Для сверки передайте исходные поля.")
            if "result" in row:
                return row["result"]
        else:
            require(all("result" in old for old in history.values()), UNKNOWN)
            op = data["operation"]
            require(not any(a and a["issue"] == data["issue"] for a in active) or op == "comment",
                    "Для активной выдачи допустим только комментарий.")
            admission = view["admission"]
            require(not admission["paused"] and (not admission["pause_at"] or admission["fresh_resume"])
                    and view["snapshot"] == data["snapshot"],
                    "Проверьте паузу, актуальные обсуждения и права участников.")
            require(issue["state"] == ("closed" if op == "reopen" else "open")
                    and not observed(api, data, view, payload),
                    "Проверьте состояние задачи: изменение уже внесено или неприменимо.")
            require(inspect_issue(api, data, allow_closed=True)["snapshot"] == view["snapshot"],
                    "Обсуждения или права изменились. Получите новый снимок.")
            row = history[key] = {
                "issue_id": issue["id"], "repo_id": api.repo_id, "bot": api.bots["develop"]["id"],
                "hash": digest(data), "operation": op, "snapshot": view["snapshot"],
                "started": datetime.now(timezone.utc).isoformat(),
            }
            flow.save(store, lock, previous, history)
            try:
                api.send(method, path, payload, expected=status)
            except Failure:
                # Даже после таймаута GitHub мог применить изменение.
                pass
            view = inspect_issue(api, data, allow_closed=True)
        effect = observed(api, data, view, payload)
        require(view["issue"]["id"] == row["issue_id"] and effect, UNKNOWN)
        result = {"issue": data["issue"], "operation": data["operation"],
                  "request_id": key, "snapshot": view["snapshot"], "status": "observed"}
        if data["operation"] == "comment":
            result["comment_id"] = effect
        saved, previous = store.snapshot()
        require(saved == history, UNKNOWN)
        row.update(result=result, finished=datetime.now(timezone.utc).isoformat())
        flow.save(store, lock, previous, history)
        return result
