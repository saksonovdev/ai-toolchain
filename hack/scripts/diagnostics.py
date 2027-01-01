"""Наблюдения workspace. Результат не участвует в выборе шага."""

import time

import gh_budget
import gh_pr
import gh_review
import reconciliation as loop
from gh_issues import number, require
from local_config import Failure, Store


def status(value="unknown", **fields):
    return {"status": value, **fields}


def worker(attempt, oc):
    session, active = loop.worker_session(attempt, oc)
    state = status("busy" if active else "idle")
    try:
        path = f"/api/session/{session}/message?order=desc&limit=1"
        message, = oc("get", path)
        if message["type"] != "assistant":
            return state, status()
        timing = message["time"]
        if not active:
            if timing.get("completed") and (message.get("error") or message.get("finish") == "error"):
                return status("failed"), status()
            return state, status()
        if message.get("finish") or message.get("error") or timing.get("completed"):
            return state, status()
        now = int(time.time() * 1000)
        if timing.get("firstToken") or timing.get("streamed") or message["content"]:
            return state, status()
        retry = message["retry"]
        count = retry["attempt"]
        elapsed = now - timing["created"]
        if (message["id"] and type(count) is int and count >= 2 and retry["error"]["type"] == "provider.transport"
                and 0 <= elapsed and now < retry["at"] and oc("get", path) == [message]
                and oc("get", "/api/session/active")[session]["type"] == "running"
                and time.time() * 1000 < retry["at"]):
            return status("waiting-provider"), status(
                "unavailable", reason="provider.transport", elapsed_ms=int(elapsed), retries=count)
    except (Failure, KeyError, TypeError, ValueError, OverflowError):
        pass
    return state, status()


def local(attempt):
    target = loop.TREES / f"ai-{attempt['issue']}"
    require(not loop.TREES.is_symlink() and not target.is_symlink()
            and (target / ".git").is_file() and not (target / ".git").is_symlink())
    with loop.directory(target):
        ops = loop.Operations(Store("github-operations"), None, attempt)
        pr = ops.pull_number()
        repo = attempt["repo_id"]
        row = gh_review.Journal(Store(f"github-review-{repo}"), None, repo).latest(pr) if pr else None
        head = loop._git("rev-parse", "HEAD")
        return loop.digest([ops.state, row, head]), pr, head, row


def checks(api, data, row):
    runs = loop.runs(api, data["sha"])
    require(len({number(r["id"]) for r in runs}) == len(runs))
    result = []
    for run in runs:
        name = run["name"]
        if name not in ("lint", "tests", "code-review"):
            continue
        if name != "code-review":
            require(number(run["app"]["id"]) == 15368)
        elif not row or run["id"] != row.get("run_id"):
            continue
        else:
            gh_review.check_run(api, row, run, run["conclusion"])
        value = {"queued": "queued", "in_progress": "in-progress"}.get(run["status"])
        if run["status"] == "completed":
            value = run["conclusion"]
            if value not in ("success", "failure", "cancelled"):
                value = "unknown"
        result.append(status(value or "unknown", name=name, id=run["id"]))
    states = {r["status"] for r in result}
    overall = next((v for v in ("failure", "cancelled", "in-progress", "queued") if v in states), "unknown")
    if (states == {"success"} and {r["name"] for r in result} == {"lint", "tests", "code-review"}
            and len(result) == len(runs) and row["status"] == "success"):
        suites = {name: [number(r["check_suite"]["id"]) for r in runs if r["name"] == name]
                  for name in ("lint", "tests")}
        if (sorted(suites["tests"]) == sorted(suites["lint"])
                and loop.ci_step(api, data, runs, verify_refs=True) == "merge"):
            overall = "success"
    return status(overall, checks=result)


def remote(api, attempt, pr, head, base, row):
    path = f"/repos/{api.repo}/pulls/{pr}"
    pull = api.get(path)
    for side in ("head", "base"):
        gh_pr.internal(api, pull[side]["repo"])
    require(number(pull["number"]) == pr and pull["head"]["ref"] == f"ai/{attempt['issue']}"
            and pull["base"]["ref"] == "main" and gh_pr.bot(api, pull["user"], "develop")
            and pull["head"]["sha"] == head and pull["base"]["sha"] == base)
    value = pull["state"]
    require(value in ("closed", "open"))
    if pull["merged"]:
        value = "merged"
    elif value == "open" and pull["draft"]:
        value = "draft"
    result = {"pull_request": status(value, number=pr, sha=head, base_sha=base)}
    if row and (row["head"], row["base"]) != (head, base):
        row = None
    try:
        if row and "review_id" in row:
            review = api.get(f"{path}/reviews/{row['review_id']}")
            gh_review.check_review(api, row, review, allow_dismissed=True)
            decision = {"APPROVED": "approved", "CHANGES_REQUESTED": "changes-requested",
                        "DISMISSED": "dismissed", "COMMENTED": "pending"}[review["state"]]
            result["review"] = status(decision, id=row["review_id"])
        elif row:
            result["review"] = status("pending")
    except (Failure, KeyError, TypeError, ValueError):
        result["review"] = status()
    data = dict(issue=attempt["issue"], pr=pr, sha=head, base_sha=base)
    try:
        result["ci"] = checks(api, data, row)
    except (Failure, KeyError, TypeError, ValueError):
        result["ci"] = status()
    latest = api.get(path)
    require(latest["head"]["sha"] == head and latest["base"]["sha"] == base
            and latest["state"] == pull["state"])
    return result


def observe(attempt, oc, scheduler, *, client=None, base=None, cache=None):
    result = {key: status() for key in ("worker", "provider", "task", "pull_request", "review", "ci")}
    result["scheduler"] = status(scheduler)
    if not attempt:
        return result
    result["task"] = status("in-progress", issue=attempt["issue"])
    try:
        result["worker"], result["provider"] = worker(attempt, oc)
        if result["worker"]["status"] in ("failed", "waiting-provider"):
            result["task"]["status"] = "blocked"
    except Exception:
        # Источник необязателен. Текст исключения может содержать данные сессии.
        pass
    if cache is None:
        return result
    try:
        key, pr, head, row = local(attempt)
        if not pr:
            return result
        if client is not None:
            cache.clear()
            measured = int(time.time())
            with gh_budget.observation():
                fields = remote(client, attempt, pr, head, base, row)
            cache.update(key=key, measured=measured, fields=fields)
        if (cache.get("key") == key and 0 <= time.time() - cache["measured"] <= 60
                and cache["fields"]["pull_request"]["base_sha"] == base and local(attempt)[0] == key):
            for name in ("pull_request", "review", "ci"):
                if name in cache["fields"]:
                    result[name] = dict(cache["fields"][name], observed_at=cache["measured"])
    except Exception:
        # Потеря наблюдения не должна менять исход уже выполненного такта.
        pass
    return result
