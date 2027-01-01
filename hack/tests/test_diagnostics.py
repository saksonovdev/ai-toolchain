"""Наблюдения без сети, ключей и реальных сессий."""

import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import diagnostics as diag


ATTEMPT = dict(issue=7, attempt="a" * 32)
HEAD, BASE = "b" * 40, "c" * 40


class WorkerTest(unittest.TestCase):
    def setUp(self):
        self.active = {"ses_test": {"type": "running"}}
        self.message = dict(type="assistant", id="msg_1", content=[], time=dict(created=1000),
                            retry=dict(attempt=3, at=9000, error=dict(type="provider.transport", message="PRIVATE")))

    def oc(self, method, path):
        self.assertEqual(method, "get")
        if path.endswith("/active"):
            return self.active
        if path.startswith("/api/session?"):
            return [dict(id="ses_test", title="queue #7 " + ATTEMPT["attempt"], time={},
                         location=dict(directory=str(diag.loop.TREES / "ai-7")))]
        return [self.message]

    def observe(self, attempt=ATTEMPT, now=5):
        with patch.object(diag.time, "time", return_value=now):
            return diag.observe(attempt, self.oc, "idle")

    def test_wait_then_progress(self):
        result = self.observe()
        self.assertEqual(result["worker"]["status"], "waiting-provider")
        self.assertEqual(result["task"]["status"], "blocked")
        self.assertEqual(result["provider"], dict(status="unavailable", reason="provider.transport",
                                                  elapsed_ms=4000, retries=3))
        self.assertNotIn("PRIVATE", json.dumps(result))
        self.assertEqual(self.observe(now=10)["worker"]["status"], "busy")
        self.message["time"]["firstToken"] = 4000
        self.assertEqual(self.observe()["provider"]["status"], "unknown")
        self.assertEqual(self.observe()["task"]["status"], "in-progress")

    def test_history_tool_failure_and_missing_source(self):
        self.message["retry"]["attempt"] = 1
        self.assertEqual(self.observe()["worker"]["status"], "busy")
        self.message["retry"]["attempt"] = 3
        self.message["content"] = [{"type": "tool"}]
        self.assertEqual(self.observe()["worker"]["status"], "busy")
        self.active.clear()
        self.message.update(finish="error", time=dict(created=1000, completed=4000))
        self.assertEqual(self.observe()["worker"]["status"], "failed")
        self.assertEqual(self.observe(dict(ATTEMPT, attempt="c" * 32))["worker"]["status"], "unknown")
        result = diag.observe(ATTEMPT, Mock(side_effect=OSError("PRIVATE")), "busy")
        self.assertEqual(result["provider"]["status"], "unknown")
        self.assertNotIn("PRIVATE", json.dumps(result))


class GitHubTest(unittest.TestCase):
    def setUp(self):
        bot = dict(login="review", id=2)
        dev = dict(login="dev", id=3)
        self.api = Mock(repo="org/project", repo_id=1, review_app_id=4,
                        bots={"develop": dev, "code-review": bot})
        repo = dict(id=1, full_name=self.api.repo)
        self.pull = dict(number=8, state="open", merged=False, draft=False, user=dev,
                         head=dict(sha=HEAD, ref="ai/7", repo=repo), base=dict(sha=BASE, ref="main", repo=repo))
        self.row = dict(head=HEAD, base=BASE, pr=8, review_id=12, run_id=13, attempt="d" * 32,
                        status="finishing", event="APPROVE")
        self.review = dict(id=12, commit_id=HEAD, user=bot, state="APPROVED", body=diag.gh_review.marker(self.row))
        self.runs = [dict(id=i, name="lint", app=dict(id=15368), status="completed",
                          conclusion="success", head_sha=HEAD) for i in (10, 11)]
        self.runs.append(dict(id=13, name="code-review", app=dict(id=4), status="in_progress",
                              head_sha=HEAD, conclusion=None, external_id=diag.gh_review.external_id(self.api, self.row)))
        self.workflows = []

        def get(path):
            if "/actions/runs?" in path:
                return dict(workflow_runs=self.workflows, total_count=len(self.workflows))
            if "/reviews/" in path:
                return self.review
            if "/check-runs" in path:
                return dict(check_runs=self.runs, total_count=len(self.runs))
            return self.pull

        self.api.get.side_effect = get

    def read(self):
        return diag.remote(self.api, ATTEMPT, 8, HEAD, BASE, self.row)

    def test_independent_states(self):
        result = self.read()
        self.assertEqual(result["review"]["status"], "approved")
        self.assertEqual(result["ci"]["status"], "in-progress")
        self.assertEqual([r["id"] for r in result["ci"]["checks"]], [10, 11, 13])
        self.review["state"] = "DISMISSED"
        self.runs.pop()
        self.assertEqual(self.read()["review"]["status"], "dismissed")
        self.assertEqual(self.read()["ci"]["status"], "unknown")
        self.row["base"] = HEAD
        self.assertNotIn("review", self.read())
        self.pull["head"]["sha"] = BASE
        self.assertRaises(diag.Failure, self.read)

    def test_snapshot_bound_to_attempt_and_time(self):
        cache = {}
        with patch.object(diag, "local", return_value=("key", 8, HEAD, self.row)) as local, \
                patch.object(diag.time, "time", return_value=500) as clock:
            def observe(client=None):
                return diag.observe(ATTEMPT, Mock(side_effect=OSError()), "idle",
                                    client=client, base=BASE, cache=cache)

            self.assertEqual(observe(self.api)["review"]["status"], "approved")
            count = self.api.get.call_count
            self.assertEqual(observe()["review"]["status"], "approved")
            clock.return_value += 61
            self.assertEqual(observe()["review"]["status"], "unknown")
            clock.return_value -= 61
            local.return_value = ("other", 8, HEAD, self.row)
            self.assertEqual(observe()["ci"]["status"], "unknown")
            self.assertEqual(self.api.get.call_count, count)

    def test_success_requires_all_jobs_and_matching_review(self):
        self.row["status"] = "success"
        self.runs[-1].update(status="completed", conclusion="success")
        target = dict(number=8, head=dict(sha=HEAD), base=dict(sha=BASE))
        for run, event in zip(self.runs[:2], ("push", "pull_request")):
            run["check_suite"] = dict(id=run["id"])
            workflow = run["id"] + 30
            run["details_url"] = f"https://github.com/org/project/actions/runs/{workflow}/job/{run['id']}"
            self.workflows.append(dict(id=workflow, check_suite_id=run["id"], path=".github/workflows/ci.yml",
                                       event=event, head_sha=HEAD, head_branch="ai/7", status="completed",
                                       conclusion="success", head_repository=dict(id=1), repository=dict(id=1),
                                       pull_requests=[target] if event == "pull_request" else []))
        self.assertEqual(self.read()["ci"]["status"], "unknown")
        self.runs.extend([dict(r, name="tests", id=r["id"] + 10) for r in self.runs[:2]])
        self.assertEqual(self.read()["ci"]["status"], "success")
        for side in ("base", "head"):
            for value in ({}, {"sha": "a" * 40}):
                with patch.dict(target, {side: value}):
                    self.assertEqual(self.read()["ci"]["status"], "unknown")
        self.runs[2]["external_id"] = "other"
        self.assertEqual(self.read()["ci"]["status"], "unknown")
        self.assertEqual(self.read()["review"]["status"], "approved")
