"""Одна ручная операция над issue и сверка по сохранённому намерению."""

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
from urllib.parse import quote

import agent_workflows as flow
from gh_issues import actor, inspect_issue, label_names, number, require, text
from local_config import Failure, Store


LABELS = {"agent:maintenance", "bug", "documentation", "enhancement"}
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
                "Выберите разрешённую служебную метку. Проверьте справочник GitHub.")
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


def manage(api, data):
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
