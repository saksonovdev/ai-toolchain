"""Публикация ревью и проверка последней попытки под общей блокировкой."""

from contextlib import contextmanager
import re
import secrets

import agent_workflows
import gh_api
from gh_pr import bot, complete, number, pull, require, sha, text
from local_config import Failure, Store


STATES = {"APPROVE": "APPROVED", "COMMENT": "COMMENTED", "REQUEST_CHANGES": "CHANGES_REQUESTED"}
# prepared: отправка не начиналась; finishing: итог готов, PATCH ещё не разрешён;
# pending: запрос мог уйти; далее только подтверждённые итоги.
STATUS = ("prepared", "finishing", "pending", "rejected", "failure", "success", "stale")
UNCERTAIN = "Результат записи неизвестен. Сверьте попытку с GitHub, не повторяйте запись."


class Journal:
    def __init__(self, store, lock, repo_id):
        self.store, self.lock = store, lock
        self.data, self.previous = store.snapshot()
        if self.data is None:
            self.data = {"schema_version": 1, "repo_id": repo_id, "attempts": {}}
        require(set(self.data) == {"schema_version", "repo_id", "attempts"}
                and number(self.data["schema_version"]) == 1 and number(self.data["repo_id"]) == repo_id
                and isinstance(self.data["attempts"], dict))
        for key, row in self.data["attempts"].items():
            require(set(row) <= {"pr", "head", "base", "attempt", "event", "status",
                                 "run_id", "review_id", "conclusion", "retired"}
                    and key == str(number(row["pr"])) and row["event"] in STATES
                    and re.fullmatch("[0-9a-f]{32}", text(row["attempt"]))
                    and row["status"] in STATUS)
            sha(row["head"])
            sha(row["base"])
            for field in ("run_id", "review_id"):
                if field in row:
                    number(row[field])
            require("review_id" not in row or "run_id" in row)
            if row["status"] == "finishing":
                # Подготовленный итог без отправки отличим от возможного PATCH.
                require("conclusion" in row)
            if row["status"] in ("success", "failure"):
                require(row["conclusion"] == row["status"])
            if row["status"] in ("prepared", "rejected"):
                require("run_id" not in row)
            if row["status"] == "stale":
                require(row["conclusion"] == "success")
            if "retired" in row:
                require(row["retired"] is True and row["event"] == "APPROVE"
                        and row["status"] == "failure" and "review_id" in row)
            if "conclusion" in row:
                require(row["conclusion"] in ("success", "failure") and "run_id" in row)
                if row["conclusion"] == "success":
                    require(row["event"] == "APPROVE" and "review_id" in row)

    def save(self, row):
        self.data["attempts"][str(row["pr"])] = row
        with self.store.stage(self.data, self.previous, self.lock) as pending:
            pending.install()
        actual, self.previous = self.store.snapshot()
        require(actual == self.data)

    def latest(self, pr):
        return self.data["attempts"].get(str(number(pr)))


@contextmanager
def locked(api):
    store = Store(f"github-review-{number(api.repo_id)}")
    with store.locked() as lock:
        yield Journal(store, lock, api.repo_id)


def external_id(api, row):
    return f"{api.repo_id}:{row['pr']}:{row['head']}:{row['base']}:{row['attempt']}"


def marker(row):
    return f"<!-- code-review:{row['attempt']} -->"


def check_run(api, row, run, conclusion=None):
    require(number(run["id"]) == row["run_id"] and run["name"] == "code-review"
            and number(run["app"]["id"]) == number(api.review_app_id)
            and run["head_sha"] == row["head"] and run["external_id"] == external_id(api, row)
            and run["status"] == ("completed" if conclusion else "in_progress")
            and run["conclusion"] == conclusion,
            "Не совпадают запуск и попытка ревью. Сверьте проверку code-review.")


def reviews(api, row):
    return f"/repos/{api.repo}/pulls/{row['pr']}/reviews"


def check_review(api, row, review, *, allow_dismissed=False):
    require(number(review["id"]) == row["review_id"] and review["commit_id"] == row["head"]
            and bot(api, review["user"], "code-review")
            and (review["state"] == STATES[row["event"]] or allow_dismissed and review["state"] == "DISMISSED")
            and text(review["body"]).rstrip().endswith(marker(row)),
            "Отзыв не подтверждён. Проверьте автора, решение и снимок PR.")


def reread(api, row, *, allow_dismissed=False):
    review = api.get(f"{reviews(api, row)}/{row['review_id']}")
    check_review(api, row, review, allow_dismissed=allow_dismissed)
    return review


def verify(api, data, base, journal, run, review):
    row = journal.latest(data["pr"])
    require(row and row["status"] == "success" and row["conclusion"] == "success"
            and row["head"] == data["sha"] and row["base"] == base,
            "Нет подтверждённого ревью текущего снимка. Проверьте журнал и последнее ревью.")
    check_run(api, row, run, "success")
    check_review(api, row, review)
    return reread(api, row)


def current_base(api, pr, base):
    return (pr["base"]["sha"] == base and
            (pr["base"]["ref"] != "main" or agent_workflows.protected_main(api) == base))


def finish(api, journal, row, conclusion):
    """Подготовка итога обратима до проверки прав. После начала отправки PATCH не повторяем."""
    row = dict(row, conclusion=conclusion)
    path = f"/repos/{api.repo}/check-runs/{row['run_id']}"
    guard = getattr(api, "before_write", None)
    if guard:
        # Отказ проверки до разрешения отправки оставляет завершение подготовленным.
        journal.save(dict(row, status="finishing"))

        def start():
            guard()
            # После этого сохранения даже при потере ответа нельзя повторять PATCH.
            journal.save(dict(row, status="pending"))
            api.before_write = guard

        api.before_write = start
    else:
        journal.save(dict(row, status="pending"))
    try:
        result = api.send("PATCH", path, {"status": "completed", "conclusion": conclusion})
    finally:
        if guard:
            api.before_write = guard
    check_run(api, row, result, conclusion)
    check_run(api, row, api.get(path), conclusion)
    journal.save(dict(row, status=conclusion))


def verdict(api, row, pr, review, *, workspace):
    """Успех подтверждаем только текущими доказательствами, иначе завершаем с failure."""
    if (workspace and row["event"] == "APPROVE" and "review_id" in row
            and review["state"] == "APPROVED" and pr["head"]["sha"] == row["head"]
            and current_base(api, pr, row["base"])):
        from gh_pr import approvals
        require(approvals(api, {"pr": row["pr"], "sha": row["head"]})[1] == review, UNCERTAIN)
        return "success"
    return "failure"


def recover(api, journal, row, pr, *, workspace=False):
    """Не возобновляем публикацию: сверяем итог или закрываем незавершённый запуск."""
    if row.get("conclusion") == "success":
        from review_recovery import audit_store
        require(audit_store(api, row).snapshot()[0] is None, UNCERTAIN)
    root = f"/repos/{api.repo}"
    if "run_id" not in row:
        result = api.get(f"{root}/commits/{row['head']}/check-runs?filter=all&per_page=100")
        matches = [run for run in complete(result["check_runs"], result["total_count"])
                   if run["external_id"] == external_id(api, row)
                   and number(run["app"]["id"]) == number(api.review_app_id)]
        if not matches:
            reviews_found = [item for item in api.pages(reviews(api, row))
                             if (item["body"] or "").rstrip().endswith(marker(row))
                             and bot(api, item["user"], "code-review")]
            if not reviews_found:
                journal.save(dict(row, status="rejected"))
                raise Failure("Предыдущая попытка сверена. Проверьте её результат. Новое ревью не отправлено.")
        require(len(matches) == 1, UNCERTAIN)
        row["run_id"] = number(matches[0]["id"])
        check_run(api, row, matches[0])
    elif "review_id" not in row and "conclusion" not in row:
        matches = [item for item in api.pages(reviews(api, row))
                   if (item["body"] or "").rstrip().endswith(marker(row))
                   and bot(api, item["user"], "code-review")]
        require(len(matches) == 1, UNCERTAIN)
        row["review_id"] = number(matches[0]["id"])
        check_review(api, row, matches[0], allow_dismissed=True)

    # finishing: отправка не начиналась, запуск ещё выполняется. Иначе сверяем итог с GitHub.
    finishing = row["status"] == "finishing"
    run = api.get(f"{root}/check-runs/{row['run_id']}")
    check_run(api, row, run, None if finishing else row.get("conclusion"))
    review = None
    if "review_id" in row:
        review = reread(api, row, allow_dismissed=True)
    if finishing or "conclusion" not in row:
        # PATCH не готовился или доказуемо не отправлялся: один раз завершаем по доказательствам.
        finish(api, journal, row, verdict(api, row, pr, review, workspace=workspace))
    else:
        # PATCH мог уйти, в том числе по старому журналу: только сверяем подтверждённый итог.
        status = row["conclusion"]
        if status == "success" and (review["state"] == "DISMISSED" or pr["head"]["sha"] != row["head"]
                                    or not current_base(api, pr, row["base"])):
            status = "stale"
        journal.save(dict(row, status=status))
    if not workspace:
        raise Failure("Предыдущая попытка сверена. Проверьте её результат. Новое ревью не отправлено.")


def payload_for(data):
    require(data.get("independent") is True and data.get("cleared") is True,
            "Подтвердите независимое ревью и проверку указаний участников.")
    event = data["event"]
    require(event in STATES and isinstance(data.get("comments", []), list),
            "Проверьте событие ревью и список комментариев.")
    payload = {"commit_id": sha(data["sha"]), "event": event, "body": text(data["body"]), "comments": []}
    for item in data.get("comments", []):
        path = text(item["path"])
        side = item.get("side", "RIGHT")
        require(side in ("LEFT", "RIGHT") and not set(path.split("/")) & {"", ".", ".."})
        payload["comments"].append({"path": path, "line": number(item["line"]),
                                    "side": side, "body": text(item["body"])})
    return payload


def publish(api, data, journal):
    payload = payload_for(data)
    pr = pull(api, data, own=False)
    require(not bot(api, pr["user"], "code-review"), "Нельзя проверять собственный PR.")
    base = sha(pr["base"]["sha"])
    require(data.get("base_sha") == base, "Проверьте diff и передайте актуальный base_sha.")
    previous = journal.latest(data["pr"])
    if previous and previous["status"] in ("pending", "finishing"):
        recover(api, journal, previous, pr)
    if data["event"] == "APPROVE":
        require(current_base(api, pr, base), "База PR отстаёт от main. Проверьте diff заново.")

    row = dict(pr=data["pr"], head=data["sha"], base=base, event=data["event"],
               attempt=secrets.token_hex(16), status="pending")
    payload["body"] += "\n\n" + marker(row)
    guard = getattr(api, "before_write", None)
    if guard:
        # Пока не сохранены оба намерения, сетевой вызов невозможен.
        journal.save(dict(row, status="prepared"))
        api.review_attempt = row["attempt"]

        def start():
            guard()
            journal.save(row)
            api.before_write = guard

        api.before_write = start
    else:
        journal.save(row)
    try:
        run = api.send("POST", f"/repos/{api.repo}/check-runs", {
            "name": "code-review", "head_sha": row["head"], "status": "in_progress",
            "external_id": external_id(api, row)}, expected=201)
    except gh_api.Rejected:
        journal.save(dict(row, status="rejected"))
        raise
    finally:
        if guard:
            api.before_write = guard
    row["run_id"] = number(run["id"])
    check_run(api, row, run)
    journal.save(row)
    if row["event"] == "APPROVE" and not current_base(api, pr, base):
        finish(api, journal, row, "failure")
        raise Failure("База изменилась до публикации одобрения. Проверьте diff заново.")
    try:
        review = api.send("POST", reviews(api, row), payload)
    except gh_api.Rejected:
        finish(api, journal, row, "failure")
        raise
    row["review_id"] = number(review["id"])
    journal.save(row)
    check_review(api, row, review)
    actual = pull(api, data, own=False)
    require(actual["base"]["sha"] == base and actual["base"]["ref"] == pr["base"]["ref"],
            "База изменилась. Проверьте diff заново.")
    reread(api, row)
    approved = row["event"] == "APPROVE"
    if approved and not current_base(api, actual, base):
        finish(api, journal, row, "failure")
        raise Failure("База изменилась после отзыва. Проверьте diff заново.")
    finish(api, journal, row, "success" if approved else "failure")
    return {"pr": data["pr"], "sha": data["sha"], "review": row["review_id"]}
