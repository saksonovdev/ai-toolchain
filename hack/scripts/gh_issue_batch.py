"""Просмотр выбранных issues и протокол с приложением владельца."""

import hashlib
import json
import os
import re
import select
import subprocess
import sys

import gh_runtime as gh
from gh_issues import inspect_issue, number, require
from local_config import Failure


APP = "/Applications/IssueApproval.app/Contents/MacOS/IssueApproval"


def parse(value, mode):
    require(re.fullmatch(r"[1-9][0-9]{0,8}(,[1-9][0-9]{0,8}){0,9}", value),
            "Укажите от 1 до 10 номеров: ISSUES=1,2.")
    ids = list(map(int, value.split(",")))
    require(len(ids) == len(set(ids)) and mode in ("preview", "confirm"),
            "Исключите повторы и выберите ISSUE_MODE=preview или confirm.")
    return ids


def row(view, approve):
    item = view["issue"]
    status = view["admission"]
    rockets = [number(r["id"]) for r in view["reactions"]
               if r["content"] == "rocket" and r["user"]["id"] == view["owner_id"]
               and r["user"]["type"] == "User"]
    require(len(rockets) <= 1)
    blocked = approve and (status["paused"] or
                           (status["pause_at"] and not status["fresh_resume"]))
    action = "blocked" if blocked else ("add" if approve else "remove")
    if not blocked and bool(rockets) == approve:
        action = "unchanged"
    return dict(number=item["number"], id=item["id"], title=item["title"],
                updated=item["updated_at"], snapshot=view["snapshot"], action=action,
                paused=status["paused"], signals=status["signals"], fresh=status["fresh"],
                reaction=rockets[0] if rockets else 0, pulls=view["linked"])


def send(process, obj):
    process.stdin.write((json.dumps(obj, ensure_ascii=True) + "\n").encode())
    process.stdin.flush()


def receive(process, expected):
    require(select.select([process.stdout], [], [], 180)[0]
            and process.stdout.readline(80) == (expected + "\n").encode(),
            "Подтверждение не получено. Сверьте состояние задач.")


def apply(api, plan):
    changes = [r for r in plan["issues"] if r["action"] != "unchanged"]
    require(all(r["action"] != "blocked" for r in changes),
            "Исключите приостановленные задачи. Сначала разберите причину паузы.")
    if not changes:
        return plan
    guard = getattr(api, "write_guard", None)
    confirmed = []
    current = changes[0]["number"]
    try:
        with subprocess.Popen([APP], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              env={}, bufsize=0) as app:
            try:
                send(app, plan)
                for entry in changes:
                    current = entry["number"]
                    receive(app, f"ready {current}")
                    data = {"issue": current}
                    before = inspect_issue(api, data)
                    require(before["snapshot"] == entry["snapshot"])
                    if guard:
                        guard()
                    send(app, {"number": current, "snapshot": entry["snapshot"]})
                    receive(app, f"done {current}")
                    after = row(inspect_issue(api, data), plan["approve"])
                    require(after["id"] == entry["id"] and after["action"] == "unchanged")
                    entry.update(after, action="added" if plan["approve"] else "removed")
                    confirmed.append(current)
                require(app.wait(timeout=10) == 0)
            finally:
                if app.poll() is None:
                    app.kill()
    except (Failure, OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        raise Failure(f"Подтверждены: {confirmed}. Сверьте #{current} и весь пакет через "
                      "ISSUE_MODE=preview. Проверьте установку приложения и авторизацию.") from None
    return plan


def fingerprint(plan):
    fields = [plan["repo"], str(plan["repoID"]), str(plan["ownerID"]),
              "approve" if plan["approve"] else "revoke"]
    fields.extend(f'{r["number"]}:{r["action"]}:{r["snapshot"]}' for r in plan["issues"])
    return hashlib.sha256("\n".join(fields).encode()).hexdigest()


def run(api, command, data):
    approve = command == "issue-approve"
    require(command in ("issue-approve", "issue-revoke"))
    rows = [row(inspect_issue(api, {"issue": n}), approve) for n in data["ids"]]
    plan = dict(repo=api.repo, repoID=api.repo_id, ownerID=api.owner_id,
                approve=approve, issues=rows)
    plan["planID"] = fingerprint(plan)
    if not data["confirm"]:
        return plan
    require(data.get("planID") == plan["planID"],
            "План отсутствует или изменился. Повторите просмотр и сверьте ISSUE_PLAN.")
    return apply(api, plan)


def invoke(args):
    require(len(args) == 1, "Передайте номера в ISSUES.")
    mode = os.environ.get("ISSUE_MODE", "preview")
    ids = parse(os.environ.get("ISSUES", ""), mode)
    cfg = gh.current()
    gh.check_origin(cfg)
    record = gh.binding(cfg)
    require(record, "Проверьте привязку GitHub Apps.")
    gh.execute(cfg, record, run, args[0], {"ids": ids, "confirm": mode == "confirm",
                                        "planID": os.environ.get("ISSUE_PLAN")}, local=False)


def main(args):
    return gh.guarded(invoke, args)
