"""Однократное отрицательное завершение проверки опубликованного отзыва."""

from datetime import datetime, timedelta, timezone

import agent_workflows as flow
import gh_pr
import gh_review
from gh_git import _git
from gh_issues import number, require, timestamp
from local_config import Store


DENIED = "Сверьте решение владельца, обе базы, запуск и отзыв. Запись запрещена."
ORIGINAL = {"REQUEST_CHANGES": "failure", "APPROVE": "success"}


def unique_review(api, row, discussion):
    reviews = [r for r in discussion["reviews"] if r["commit_id"] == row["head"]
               and gh_pr.bot(api, r["user"], "code-review")]
    require(len(reviews) == 1, DENIED)
    review = reviews[0]
    gh_review.check_review(api, row, review)
    return review


def permission(api, data, row, discussion):
    review = unique_review(api, row, discussion)
    expected = (f"/ai-toolchain fail-review {api.repo_id} {data['issue']} {row['pr']} "
                f"{row['review_id']} {row['run_id']} {row['head']} {row['base']} {data['base_sha']}")
    comments = discussion["comments"]
    require(comments and number(comments[-1]["id"]) == data["failure_comment"], DENIED)
    comment = comments[-1]
    require(number(comment["user"]["id"]) == api.owner_id and comment["user"]["type"] == "User"
            and comment["body"] == expected and comment["created_at"] == comment["updated_at"], DENIED)
    created = timestamp(comment["created_at"])
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    require(timestamp(review["submitted_at"]) < created and timedelta() <= now - created < timedelta(days=1),
            DENIED)


def check_audit(api, saved, row, ops, base, root):
    original = dict(row, status="pending", conclusion=ORIGINAL[row["event"]])
    original.pop("retired", None)
    require(saved and saved["review"] == original
            and saved["operations"]["attempt"] == ops.state["attempt"]
            and saved["operations"]["intent"] == ops.state["intent"]
            and saved["owner"] == api.owner_id, DENIED)
    authorized = gh_pr.sha(saved["base"])
    for older, newer in ((row["base"], authorized), (authorized, base)):
        if older != newer:
            _git("merge-base", "--is-ancestor", older, newer, cwd=root)


def audit_store(api, row):
    return Store(f"review-failure-{api.repo_id}-{number(row['run_id'])}")


def confirm_interrupted(api, ops, row, base, root, checks, discussion):
    """Scheduler сверяет только уже записанный итог аварийной операции."""
    require(row["event"] in ORIGINAL and row["status"] == "failure"
            and row["conclusion"] == "failure" and flow.protected_main(api) == base, DENIED)
    flow.verify_checkout(base, root)
    saved, _ = audit_store(api, row).snapshot()
    # У штатного REQUEST_CHANGES на прежней базе нет аварийного аудита.
    if saved is not None or base != row["base"] or row["event"] == "APPROVE":
        check_audit(api, saved, row, ops, base, root)
        unique_review(api, row, discussion)
    gh_review.reread(api, row)
    matches = [r for r in checks if r["name"].casefold() == "code-review"]
    require(len(matches) == 1, DENIED)
    gh_review.check_run(api, row, matches[0], "failure")


def verify_base(api, row, base, root):
    require(flow.protected_main(api) == gh_pr.sha(base), DENIED)
    flow.verify_checkout(base, root)
    if row["base"] != base:
        _git("merge-base", "--is-ancestor", row["base"], base, cwd=root)


def evidence(api, data, row, root, snapshot_base):
    pr = gh_pr.pull(api, data)
    base = gh_pr.sha(data["base_sha"])
    require(pr["head"]["ref"] == f"ai/{data['issue']}" and pr["base"]["sha"] == snapshot_base
            and snapshot_base in (row["base"], base), DENIED)
    verify_base(api, row, base, root)
    gh_review.reread(api, row)
    result = api.get(f"/repos/{api.repo}/commits/{row['head']}/check-runs?filter=all&per_page=100")
    runs = [r for r in gh_pr.complete(result["check_runs"], result["total_count"])
            if r["name"].casefold() == "code-review"]
    require(len(runs) == 1, DENIED)
    run = runs[0]
    completed = run["status"] == "completed"
    gh_review.check_run(api, row, run, "failure" if completed else None)
    return pr, completed


def finish_failure(api, data, row, journal, ops, view, root, guard):
    require(row["event"] == data["event"] and row["event"] in ORIGINAL
            and row["status"] in ("pending", "failure")
            and row.get("conclusion") == (ORIGINAL[row["event"]] if row["status"] == "pending" else "failure")
            and row["pr"] == data["pr"]
            and row.get("review_id") and row.get("run_id"), DENIED)
    snapshot_base = view["pulls"][0]["base_sha"]
    pr, completed = evidence(api, data, row, root, snapshot_base)
    audit = audit_store(api, row)
    with audit.locked() as lock:
        saved, previous = audit.snapshot()
        if row["event"] == "APPROVE" and completed:
            require(saved is not None, DENIED)
        if completed and saved is not None:
            # Сверка уже выполненного PATCH не требует продления разрешения.
            check_audit(api, saved, row, ops, data["base_sha"], root)
            unique_review(api, row, view["pulls"][0])
            require(saved["comment"] == data["failure_comment"], DENIED)
        else:
            permission(api, data, row, view["pulls"][0])
        if not completed:
            require(saved is None and row["status"] == "pending",
                    "Аварийная попытка уже зарегистрирована. Сверьте результат без повтора PATCH.")

            def authorize():
                fresh = guard()
                permission(api, data, row, fresh["pulls"][0])
                require(not evidence(api, data, row, root, snapshot_base)[1], DENIED)
                # Сохраняем резервную копию до сети. Потеря ответа не разрешает повтор.
                record = dict(review=row, operations=ops.state, owner=api.owner_id,
                              comment=data["failure_comment"], base=data["base_sha"],
                              snapshot=fresh["snapshot"], started=datetime.now(timezone.utc).isoformat())
                flow.save(audit, lock, previous, record)
                require(audit.snapshot()[0] == record, DENIED)

            api.before_write = authorize
            try:
                result = api.send("PATCH", f"/repos/{api.repo}/check-runs/{row['run_id']}",
                                  {"status": "completed", "conclusion": "failure"})
            finally:
                api.before_write = guard
            gh_review.check_run(api, row, result, "failure")
        # Сверяем только failure. Исходное ожидание success остаётся в аудите.
        failed = dict(row, conclusion="failure")
        if row["event"] == "APPROVE":
            failed["retired"] = True
        gh_review.recover(api, journal, failed, pr, workspace=True)
        require(journal.latest(row["pr"])["status"] == "failure", DENIED)
