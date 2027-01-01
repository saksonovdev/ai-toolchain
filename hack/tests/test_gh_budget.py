"""Общий бюджет GitHub, авторизация чтений и границы записи."""

from copy import deepcopy
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import time as time_module
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import gh_budget
import gh_budget_core as core
from local_config import Failure
from gh_api import API, RateLimited, TemporaryFailure


SPEC = importlib.util.spec_from_file_location(
    "gh_runtime", Path(__file__).resolve().parents[1] / "scripts" / "gh_runtime.py",
)
gh = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(gh)


@contextlib.contextmanager
def checkout():
    previous = os.getcwd()
    with tempfile.TemporaryDirectory() as directory:
        os.chdir(directory)
        try:
            subprocess.run(
                ["/usr/bin/git", "init", "-q", "--template="],
                cwd=directory, check=True,
                env={"PATH": "/usr/bin:/bin", "HOME": directory,
                     "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"},
            )
            (Path(directory) / ".gitignore").write_text("/.local/\n", encoding="utf-8")
            with (Path(directory) / ".git/config").open("a") as config:
                config.write('[remote "origin"]\n\turl = https://github.com/example/work.git\n')
            yield Path(directory)
        finally:
            os.chdir(previous)


def quota_file():
    return Path(".local/config/github-quota/manifest.json")


def load_branch_check():
    path = Path(__file__).resolve().parents[1] / "scripts" / "branch-check.py"
    source = path.read_text().rsplit("\ntry:\n    check()", 1)[0]
    namespace = {"__name__": "branch_check"}
    exec(compile(source, str(path), "exec"), namespace)
    return namespace


class BudgetTests(unittest.TestCase):
    def setUp(self):
        self.now = 1_800_000_000

    def reserve(self, budget, scope, role="develop", **kwargs):
        with patch.object(gh_budget.time, "time", return_value=self.now):
            return budget.reserve(scope, role=role, **kwargs)

    def complete(self, budget, reservation, outcome):
        with patch.object(gh_budget.time, "time", return_value=self.now):
            budget.complete(reservation, outcome)

    def test_background_leaves_headroom_with_inflight_requests(self):
        with checkout():
            budget = gh_budget.Budget()
            for resource, floor in (("rest", 100), ("graphql", 10)):
                scope = "installation:100:" + resource
                reset = self.now + 600
                self.complete(budget, self.reserve(budget, scope),
                              dict(kind="success", remaining=floor + 1, reset=reset))
                with gh_budget.observation():
                    held = self.reserve(budget, scope)
                    for _ in range(2):
                        with self.assertRaises(gh_budget.ObservationDeferred) as caught:
                            self.reserve(gh_budget.Budget(), scope)
                        self.assertEqual(caught.exception.until, reset)
                        self.assertIn("резерв", str(caught.exception))
                required = self.reserve(budget, scope)
                entry = budget.snapshot(self.now)["scopes"][scope]
                self.assertEqual((entry["until"], entry["deferred"]), (0, 2))
                self.assertEqual(len(entry["reservations"]), 2)
                for request in (held, required):
                    budget.release(request, now=self.now)
                self.now = reset
                with gh_budget.observation():
                    self.reserve(budget, scope)

    def test_late_response_cannot_reopen_background_budget(self):
        with checkout():
            for resource, floor in (("rest", 100), ("graphql", 10)):
                with self.subTest(resource=resource):
                    budget = gh_budget.Budget()
                    scope = "installation:100:" + resource
                    reset = self.now + 600
                    self.complete(budget, self.reserve(budget, scope),
                                  dict(kind="success", remaining=floor + 2, reset=reset))
                    with gh_budget.observation():
                        first = self.reserve(budget, scope)
                        second = self.reserve(budget, scope)
                    self.complete(budget, second, dict(kind="success", remaining=floor, reset=reset))
                    self.complete(budget, first, dict(kind="success", remaining=floor + 1, reset=reset))
                    budget = gh_budget.Budget()
                    entry = budget.snapshot(self.now)["scopes"][scope]
                    self.assertEqual((entry["remaining"], entry["reservations"]), (floor, []))
                    with gh_budget.observation(), self.assertRaises(gh_budget.ObservationDeferred) as blocked:
                        self.reserve(budget, scope)
                    self.assertEqual(blocked.exception.until, reset)
                    self.complete(budget, self.reserve(budget, scope),
                                  dict(kind="success", remaining=floor - 1, reset=reset))
                    self.now = reset
                    with gh_budget.observation():
                        self.complete(budget, self.reserve(budget, scope),
                                      dict(kind="success", remaining=999, reset=reset + 600))
                        self.assertEqual(budget.snapshot(self.now)["scopes"][scope]["remaining"], 999)
                        budget.release(self.reserve(budget, scope), now=self.now)

    def test_missing_headers_cannot_erase_an_active_window(self):
        state = core.new_state(self.now)
        scope = "installation:100:rest"
        reset = self.now + 600
        for headers in (dict(remaining=101, reset=reset), {}, dict(remaining=102)):
            row = core.reserve(state, scope, self.now)
            entry = core.complete(state, row, dict(kind="success", **headers), self.now)
        self.assertEqual((entry["remaining"], entry["reset"]), (100, reset))
        with self.assertRaises(core.BudgetBlocked):
            gh_budget.check_observation(state, scope, "develop", self.now)

    def test_scopes_share_one_budget_per_installation_and_resource(self):
        with checkout():
            budget = gh_budget.Budget()
            rest = self.reserve(budget, "installation:100:rest")
            other = self.reserve(budget, "installation:100:rest")
            graph = self.reserve(budget, "installation:100:graphql")
            second = self.reserve(budget, "installation:200:rest")
            app = self.reserve(budget, "app:11:rest")
            anon = self.reserve(budget, "anonymous:api.github.com")
            self.assertEqual({rest.scope, other.scope}, {"installation:100:rest"})
            self.assertEqual(graph.scope, "installation:100:graphql")
            self.assertEqual(second.scope, "installation:200:rest")
            self.assertEqual(app.scope, "app:11:rest")
            self.assertEqual(anon.scope, "anonymous:api.github.com")
            self.now += 1
            self.complete(budget, rest, {"kind": "success", "status": 200,
                                         "remaining": 0, "reset": self.now + 600,
                                         "limit": 5000})
            self.complete(budget, other, {"kind": "success", "status": 200,
                                          "remaining": 0, "reset": self.now + 600,
                                          "limit": 5000})
            self.now += 1
            with self.assertRaises(RateLimited) as error:
                self.reserve(budget, "installation:100:rest")
            self.assertEqual(error.exception.until, self.now + 599)
            self.assertEqual(error.exception.role, "develop")
            self.assertIn("UTC", str(error.exception))
            self.assertIn("Остаток: 0", str(error.exception))
            self.assertIn("источник: header", str(error.exception))
            self.assertTrue(self.reserve(budget, "installation:100:graphql"))
            self.assertTrue(self.reserve(budget, "installation:200:rest"))
            self.assertTrue(self.reserve(budget, "app:11:rest"))
            state = json.loads(quota_file().read_text())
            self.assertEqual(stat.S_IMODE(quota_file().stat().st_mode), 0o600)
            self.assertNotIn("ghs_", quota_file().read_text())
            self.assertNotIn("synthetic", quota_file().read_text())
            self.assertEqual(state["schema_version"], 2)
            rest_entry = state["scopes"]["installation:100:rest"]
            self.assertEqual((rest_entry["remaining"], rest_entry["source"],
                              rest_entry["deferred"]), (0, "header", 1))

    def test_one_probe_at_window_boundary_and_stale_response_is_ignored(self):
        with checkout():
            budget = gh_budget.Budget()
            reservation = self.reserve(budget, "installation:100:rest")
            self.complete(budget, reservation, {"kind": "rate_limited", "status": 403,
                                                "until": self.now + 300,
                                                "remaining": 0, "reset": self.now + 300})
            self.now += 300
            first = self.reserve(budget, "installation:100:rest")
            self.assertTrue(first.probe)
            with self.assertRaises(TemporaryFailure) as waiting:
                self.reserve(budget, "installation:100:rest")
            self.assertEqual(waiting.exception.until, self.now + core.PROBE_LEASE)
            self.assertIn("Контрольная проба", str(waiting.exception))
            # Новое ограничение из другого процесса не снимается поздним успехом.
            self.now += 1
            recorded_until = self.now + 900
            gh_budget.record_restriction("installation:100:rest", recorded_until,
                                         role="code-review", reason="temporary",
                                         now=self.now)
            self.now += 1
            self.complete(budget, first, {"kind": "success", "status": 200,
                                          "remaining": 10, "reset": self.now + 3000,
                                          "role": "develop"})
            self.now += 1
            with self.assertRaises(TemporaryFailure) as restricted:
                self.reserve(budget, "installation:100:rest")
            self.assertEqual(restricted.exception.until, recorded_until)
            self.assertEqual(restricted.exception.role, "code-review")

    def test_retry_after_late_deadline_and_local_backoff(self):
        self.assertEqual(core.parse_retry_after("120", 1000), 1120)
        self.assertEqual(core.parse_retry_after("Thu, 01 Jan 1970 00:30:00 GMT", 1000), 1800)
        self.assertEqual(core.parse_retry_after("bad", 1000), None)
        meta = core.parse_meta({"Retry-After": "120", "X-RateLimit-Remaining": "0",
                                "X-RateLimit-Reset": "2000", "X-RateLimit-Limit": "60"}, 403, 1000)
        self.assertEqual(meta["until"], 2000)
        self.assertEqual(core.classify(403, 200, meta, 1000)[0], "rate_limited")
        self.assertEqual(core.classify(403, 200, core.parse_meta(
            {"X-RateLimit-Remaining": "5"}, 403, 1000), 1000)[0], "denied")
        self.assertEqual(core.classify(503, 200, core.parse_meta({}, 503, 1000), 1000)[0], "temporary")
        with checkout():
            budget = gh_budget.Budget()
            reservation = self.reserve(budget, "installation:100:rest")
            self.complete(budget, reservation, {"kind": "rate_limited", "status": 429,
                                                "remaining": None, "reset": None})
            entry = json.loads(quota_file().read_text())["scopes"]["installation:100:rest"]
            self.assertEqual(entry["until"], self.now + 60)
            self.assertEqual(entry["reason"], "rate-limited")
            self.now += 60
            second = self.reserve(budget, "installation:100:rest")
            self.complete(budget, second, {"kind": "rate_limited", "status": 429,
                                           "remaining": None, "reset": None})
            entry = json.loads(quota_file().read_text())["scopes"]["installation:100:rest"]
            self.assertEqual(entry["until"], self.now + 120)
            # Срок и счетчик сохраняются между процессами.
            self.now += 10
            with patch.object(gh_budget.time, "time", return_value=self.now):
                with self.assertRaises(RateLimited) as restored:
                    gh_budget.Budget().reserve("installation:100:rest", role="develop")
            self.assertEqual(restored.exception.until, self.now + 110)

    def test_rollback_tamper_and_unknown_remaining_diagnostics(self):
        with checkout():
            budget = gh_budget.Budget()
            self.assertIn("данных о расходе нет", budget.describe(self.now)[0])
            reservation = self.reserve(budget, "installation:100:rest")
            self.complete(budget, reservation, {"kind": "success", "status": 200})
            lines = budget.describe(self.now)
            self.assertIn("остаток неизвестен", lines[0])
            self.assertIn("источник none", lines[0])
            reservation = self.reserve(budget, "installation:100:rest")
            self.complete(budget, reservation, {"kind": "success", "status": 200,
                                                "remaining": 42, "limit": 5000,
                                                "reset": self.now + 1200})
            line = budget.describe(self.now)[0]
            self.assertIn("остаток 42", line)
            self.assertIn("источник header", line)
            self.assertIn("UTC", line)
            with self.assertRaisesRegex(Failure, "откатились"):
                budget.snapshot(self.now - 1)
            path = quota_file()
            original = path.read_text()
            data = json.loads(original)
            data["scopes"]["installation:100:rest"]["until"] = 5
            path.write_text(json.dumps(data))
            with self.assertRaises(Failure):
                budget.snapshot(self.now)
            path.write_text("{broken")
            with self.assertRaises(Failure):
                budget.reserve("installation:100:rest")

    def test_snapshot_reads_time_after_state_and_rejects_real_rollback(self):
        with checkout():
            budget = gh_budget.Budget()
            with patch.object(gh_budget.time, "time", return_value=self.now):
                budget.reserve("installation:100:rest")
            clock = {"now": self.now}
            original = budget.store.snapshot

            def snapshot():
                data, previous = original()
                data = deepcopy(data)
                data["observed_at"] = self.now + 1
                clock["now"] = self.now + 1
                return data, previous

            with patch.object(budget.store, "snapshot", side_effect=snapshot), \
                    patch.object(gh_budget.time, "time", side_effect=lambda: clock["now"]):
                state = budget.snapshot()
            self.assertEqual(state["observed_at"], self.now + 1)
            path = quota_file()
            data = json.loads(path.read_text())
            data["observed_at"] = self.now + 5
            path.write_text(json.dumps(data))
            with patch.object(gh_budget.time, "time", return_value=self.now), \
                    self.assertRaisesRegex(Failure, "откатились"):
                budget.snapshot()

    def test_locked_operations_read_time_under_lock(self):
        with checkout():
            budget = gh_budget.Budget()
            clock = {"now": self.now}
            with patch.object(gh_budget.time, "time", side_effect=lambda: clock["now"]):
                budget.reserve("installation:100:rest")
            original = gh_budget.Store.locked

            @contextlib.contextmanager
            def racing(store):
                with original(store) as lock:
                    clock["now"] += 1
                    path = quota_file()
                    data = json.loads(path.read_text())
                    data["observed_at"] = clock["now"]
                    path.write_text(json.dumps(data))
                    yield lock

            scope = "installation:100:rest"
            with patch.object(gh_budget.time, "time", side_effect=lambda: clock["now"]), \
                    patch.object(gh_budget.Store, "locked", racing):
                reservation = budget.reserve(scope)
                budget.complete(reservation, {"kind": "success", "status": 200,
                                              "remaining": 100, "reset": clock["now"] + 600})
                held = budget.reserve(scope)
                budget.release(held)
                budget.record_restriction(scope, clock["now"] + 1000,
                                          role="develop", reason="temporary")
                gh_budget.record_restriction(scope, clock["now"] + 1000,
                                             role="develop", reason="temporary")
                gh_budget.clear_restriction(scope)

    def test_read_only_operations_read_time_after_snapshot(self):
        with checkout():
            budget = gh_budget.Budget()
            clock = {"now": self.now}
            with patch.object(gh_budget.time, "time", side_effect=lambda: clock["now"]):
                budget.reserve("installation:100:rest")
            original = gh_budget.Store.snapshot

            def snapshot(store):
                data, previous = original(store)
                clock["now"] += 1
                data = deepcopy(data)
                data["observed_at"] = clock["now"]
                return data, previous

            with patch.object(gh_budget.time, "time", side_effect=lambda: clock["now"]), \
                    patch.object(gh_budget.Store, "snapshot", snapshot):
                self.assertIn("Квота GitHub", budget.describe()[0])
                gh_budget.require_restriction("installation:200:rest")

    def test_operations_reject_real_clock_rollback(self):
        with checkout():
            budget = gh_budget.Budget()
            with patch.object(gh_budget.time, "time", return_value=self.now):
                first = budget.reserve("installation:100:rest")
                second = budget.reserve("installation:100:rest")
            calls = (
                lambda: budget.reserve("installation:100:rest"),
                lambda: budget.complete(first, {"kind": "success", "status": 200}),
                lambda: budget.release(second),
                lambda: budget.record_restriction("installation:100:rest", self.now + 100,
                                                  role="develop", reason="temporary"),
                lambda: gh_budget.record_restriction("installation:100:rest", self.now + 100,
                                                     role="develop", reason="temporary"),
                lambda: gh_budget.clear_restriction("installation:100:rest"),
                lambda: gh_budget.require_restriction("installation:100:rest"),
                lambda: budget.describe(),
            )
            with patch.object(gh_budget.time, "time", return_value=self.now - 1):
                for call in calls:
                    with self.subTest(call=call):
                        with self.assertRaisesRegex(Failure, "откатились"):
                            call()

    def test_branch_check_budget_reads_time_under_lock_and_rejects_rollback(self):
        with checkout():
            namespace = load_branch_check()
            path = quota_file()
            clock = {"now": self.now}
            with patch.object(gh_budget.time, "time", side_effect=lambda: clock["now"]):
                reservation = namespace["budget_reserve"]("anonymous:api.github.com")
                namespace["budget_complete"](reservation, {
                    "kind": "success", "status": 200,
                    "remaining": 100, "reset": self.now + 600})
            original = namespace["BudgetLock"]

            @contextlib.contextmanager
            def racing_lock():
                with original() as lock:
                    clock["now"] += 1
                    data = json.loads(path.read_text())
                    data["observed_at"] = clock["now"]
                    path.write_text(json.dumps(data))
                    yield lock

            class Response:
                url = "https://api.github.com/check"
                status = 200
                headers = {}

                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return False

                def read(self, limit=-1):
                    return b"{}"

            with patch.object(gh_budget.time, "time", side_effect=lambda: clock["now"]), \
                    patch.dict(namespace, {"BudgetLock": racing_lock}), \
                    patch.object(namespace["urllib"].request, "urlopen", return_value=Response()):
                result = namespace["api_call"]("Проверка", "GET", "/check", None,
                                               "anonymous:api.github.com")
            self.assertEqual(result, {})
            self.assertEqual(json.loads(path.read_text())["observed_at"], clock["now"])
            with patch.object(gh_budget.time, "time", side_effect=lambda: clock["now"]), \
                    patch.dict(namespace, {"BudgetLock": racing_lock}):
                held = namespace["budget_reserve"]("installation:100:rest")
                namespace["budget_release"](held)
                namespace["check_known_restriction"]("installation:100:rest")
            observed = json.loads(path.read_text())["observed_at"]
            with patch.object(gh_budget.time, "time", return_value=observed - 1), \
                    self.assertRaisesRegex(namespace["CheckFailure"], "откатились"):
                namespace["budget_reserve"]("anonymous:api.github.com")

    def test_stale_probe_after_crash_is_not_refunded(self):
        with checkout():
            budget = gh_budget.Budget()
            reservation = self.reserve(budget, "installation:100:rest")
            self.complete(budget, reservation, {"kind": "success", "status": 200,
                                                "remaining": 5, "reset": self.now + 10000})
            self.now += 1
            gh_budget.record_restriction("installation:100:rest", self.now + 100,
                                         role="develop", reason="temporary", now=self.now)
            self.now += 100
            crashed = self.reserve(budget, "installation:100:rest")
            self.assertTrue(crashed.probe)
            # Процесс упал после резерва: срок пробы истекает, стоимость не возвращается.
            self.now += core.PROBE_LEASE + 1
            continuation = self.reserve(budget, "installation:100:rest")
            self.assertTrue(continuation.probe)
            entry = json.loads(quota_file().read_text())["scopes"]["installation:100:rest"]
            self.assertEqual(entry["remaining"], 4)
            self.assertEqual(entry["sent"], 1)
            self.complete(budget, continuation, {"kind": "success", "status": 200,
                                                 "remaining": 3, "reset": self.now + 10000})

    def test_complete_and_clear_preserve_other_scopes(self):
        with checkout():
            budget = gh_budget.Budget()
            self.reserve(budget, "installation:100:rest")
            self.reserve(budget, "installation:200:rest")
            gh_budget.record_restriction("anonymous:api.github.com", self.now + 50,
                                         role="develop", reason="remaining-zero", now=self.now)
            gh_budget.clear_restriction("anonymous:api.github.com", now=self.now + 1)
            data = json.loads(quota_file().read_text())
            self.assertNotIn("anonymous:api.github.com", data["scopes"])
            self.assertIn("installation:100:rest", data["scopes"])
            self.assertIn("installation:200:rest", data["scopes"])


class FakeResponse:
    def __init__(self, status=200, body=b"{}", headers=None):
        self.status = status
        self.body = body
        self.headers = headers or {}
        self.length = 0

    def getheader(self, name):
        return self.headers.get(name)

    def getheaders(self):
        return list(self.headers.items())

    def read(self, limit=-1):
        return self.body


class FakeConnection:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error
        self.requests = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def request(self, method, path, body=None, headers=None):
        self.requests.append((method, path, body, headers))

    def getresponse(self):
        if self.error is not None:
            raise self.error
        return self.response


class GitHubBudgetTests(unittest.TestCase):
    def test_transport_reserves_before_network_and_persists_deadline(self):
        with checkout():
            now = int(time_module.time())
            connection = FakeConnection(FakeResponse(200, headers={
                "X-RateLimit-Remaining": "0", "X-RateLimit-Limit": "60",
                "X-RateLimit-Reset": str(now + 900)}))
            with patch.object(gh, "connection", return_value=connection), \
                    patch("time.time", return_value=now):
                github = gh.GitHub()
                response = github.call("Проверка", "GET", "/repos/example/work/branches/main",
                                       None, scope="anonymous:api.github.com", role="develop")
                self.assertEqual(response, {})
                self.assertEqual(len(connection.requests), 1)
                with self.assertRaises(RateLimited) as error:
                    github.call("Проверка", "GET", "/repos/example/work/branches/main",
                                None, scope="anonymous:api.github.com", role="develop")
                self.assertEqual(error.exception.until, now + 900)
                self.assertEqual(len(connection.requests), 1)
            data = json.loads(quota_file().read_text())
            entry = data["scopes"]["anonymous:api.github.com"]
            self.assertEqual((entry["remaining"], entry["source"], entry["sent"],
                              entry["deferred"]), (0, "header", 1, 1))

    def test_lost_response_is_temporary_and_never_retried(self):
        with checkout():
            connection = FakeConnection(error=TimeoutError("timeout"))
            with patch.object(gh, "connection", return_value=connection):
                github = gh.GitHub()
                with self.assertRaises(TemporaryFailure):
                    github.call("Отправка", "POST", "/repos/example/work/issues/1/comments",
                                "ghs_test", scope="installation:500:rest", role="develop",
                                payload={"body": "x"})
                with self.assertRaises(TemporaryFailure):
                    github.call("Отправка", "POST", "/repos/example/work/issues/1/comments",
                                "ghs_test", scope="installation:500:rest", role="develop",
                                payload={"body": "x"})
                self.assertEqual(len(connection.requests), 1)
            entry = json.loads(quota_file().read_text())["scopes"]["installation:500:rest"]
            self.assertEqual(entry["reason"], "temporary")
            self.assertEqual(entry["sent"], 1)
            self.assertNotIn("ghs_test", quota_file().read_text())

    def test_graphql_limit_error_is_recorded_without_using_partial_data(self):
        with checkout():
            now = int(time_module.time())
            connection = FakeConnection(FakeResponse(200, body=json.dumps({
                "errors": [{"type": "RATE_LIMITED", "message": "rate limit"}],
                "data": {"repository": {"issue": None}}}).encode(), headers={
                    "X-RateLimit-Remaining": "10", "X-RateLimit-Reset": str(now + 600)}))
            with patch.object(gh, "connection", return_value=connection), \
                    patch("time.time", return_value=now):
                github = gh.GitHub()
                record = {"repo": "example/work", "repo_id": 20, "owner_id": 9,
                          "bots": {}, "app_ids": {"develop": "11", "code-review": "12"}}
                api = API(record, github, "ghs_test", approvers=[],
                          budget_base="installation:500", budget_role="develop")
                with self.assertRaises(Failure):
                    api.send("POST", "/graphql", {"query": "\nquery { x }", "variables": {}})
                self.assertEqual(len(connection.requests), 1)
            entry = json.loads(quota_file().read_text())["scopes"]["installation:500:graphql"]
            self.assertEqual(entry["reason"], "rate-limited")
            self.assertGreaterEqual(entry["until"], now + 600)

    def test_write_refusal_happens_before_write_hooks_and_network(self):
        with checkout():
            connection = FakeConnection(FakeResponse(status=201, body=b"{}"))
            with patch.object(gh, "connection", return_value=connection):
                github = gh.GitHub()
                record = {"repo": "example/work", "repo_id": 20, "owner_id": 9,
                          "bots": {}, "app_ids": {"develop": "11", "code-review": "12"}}
                calls = []

                def guard():
                    calls.append("guard")

                def before_write():
                    calls.append("before_write")

                api = API(record, github, "ghs_test", approvers=[], write_guard=guard,
                          budget_base="installation:500", budget_role="develop")
                # Ограничение до резерва: запись не разрешается и хуки не вызываются.
                until = int(time_module.time()) + 600
                gh_budget.record_restriction("installation:500:rest", until,
                                             role="develop", reason="rate-limited",
                                             now=int(time_module.time()))
                api.before_write = before_write
                with self.assertRaises(RateLimited):
                    api.send("POST", "/repos/example/work/issues/1/assignees",
                             {"assignees": ["dev[bot]"]}, expected=201)
                self.assertEqual(calls, [])
                self.assertEqual(connection.requests, [])
                # После снятия ограничения резерв и вызов идут после проверок.
                gh_budget.clear_restriction("installation:500:rest", now=until + 1)
                with patch("time.time", return_value=until + 1):
                    api.send("POST", "/repos/example/work/issues/1/assignees",
                             {"assignees": ["dev[bot]"]}, expected=201)
                self.assertEqual(calls, ["guard", "before_write"])
                self.assertEqual(len(connection.requests), 1)


class PermissionTests(unittest.TestCase):
    def setUp(self):
        self.cfg = gh.configuration("Example", "Work", "Test-Mac",
                                    {"develop": "11", "code-review": "12"})
        self.record = {"repo": "example/work", "repo_id": 20, "owner_id": 9,
                       "visibility": "private", "app_ids": {"develop": "11", "code-review": "12"}}

    def fake(self, granted):
        log = []
        app_id = 11
        responses = {
            "/app": {"id": app_id, "permissions": granted, "slug": "develop"},
            "/repos/example/work/installation": {
                "id": 111, "app_id": app_id, "account": {"login": "Example", "id": 9, "type": "User"},
                "repository_selection": "selected", "permissions": granted, "suspended_at": None},
            "/app/installations/111/access_tokens": {
                "permissions": granted, "token": "ghs_synthetic", "repository_selection": "selected"},
            "/apps/develop": {"id": app_id},
            "/installation/repositories?per_page=2": {
                "total_count": 1,
                "repositories": [{"id": 20, "full_name": "Example/Work", "private": True,
                                  "visibility": "private",
                                  "owner": {"id": 9, "login": "Example", "type": "User"}}]},
            "/users/develop%5Bbot%5D": {"id": 41, "type": "Bot", "login": "develop[bot]"},
        }

        class Transport:
            def call(self, step, method, path, credential, **kwargs):
                log.append((method, path, credential, kwargs))
                return deepcopy(responses[path])

        return Transport(), log

    @patch.object(gh, "app_jwt", return_value="mock-jwt")
    def test_missing_operation_permissions_are_named_without_network(self, _jwt):
        base = {"metadata": "read", "contents": "write", "pull_requests": "write",
                "issues": "write"}
        transport, log = self.fake(base)
        with self.assertRaisesRegex(gh.Failure, "actions: read"):
            gh.verify_role(transport, self.cfg, "develop", b"pem", target=self.record,
                           required={"checks": "read", "actions": "read"})
        self.assertEqual([call[1] for call in log], ["/app"])
        granted = {**base, "checks": "read", "actions": "read"}
        transport, log = self.fake(granted)
        facts = {}
        gh.verify_role(transport, self.cfg, "develop", b"pem", target=self.record,
                       required={"checks": "read", "actions": "read"}, facts=facts)
        mint = next(call for call in log if "access_tokens" in call[1])
        self.assertEqual(mint[3]["payload"]["permissions"], granted)
        self.assertEqual(facts["installation_id"], 111)


class TimerBudgetTests(unittest.TestCase):
    def test_timer_shares_installation_restriction_with_cli(self):
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
        import workspace as ws

        with checkout():
            for directory in (Path(".local"), Path(".local/config"), Path(".local/config/github"),
                              Path(".local/config/github-audit")):
                directory.mkdir(mode=0o700, exist_ok=True)
            manifest = Path(".local/config/github/manifest.json")
            manifest.write_text(json.dumps({
                "schema_version": 2,
                "repository": {"owner": "saksonovdev", "name": "ai-toolchain"},
                "workstation": "test-mac",
                "apps": {
                    "develop": {"app_id": "11"},
                    "code-review": {"app_id": "12", "credentials": {"macos_keychain": {
                        "service": "gh/saksonovdev/ai-toolchain/code-review/test-mac/key-01",
                        "account": "github-app-private-key"}}},
                },
                "context": {"workflow": {
                    "repo": "saksonovdev/ai-toolchain", "repo_id": 1483171763,
                    "owner_id": 226251363, "visibility": "public",
                    "app_ids": {"develop": "11", "code-review": "12"},
                }},
            }), encoding="utf-8")
            manifest.chmod(0o600)
            audit = Path(".local/config/github-audit/manifest.json")
            audit.write_text(json.dumps({
                "schema_version": 1, "state": "confirmed",
                "binding": {"repo_id": 1483171763, "app_ids": {"code-review": "12"}},
                "apps": {"code-review": {"installation_id": 200}},
            }), encoding="utf-8")
            audit.chmod(0o600)
            now = 1_800_000_000
            gh_budget.record_restriction("installation:200:rest", now + 600,
                                         role="develop", reason="rate-limited", now=now)
            stub = f"""import json, time, subprocess, urllib.request
time.time = lambda: {now}
count = 0
def fake_urlopen(request, timeout=None):
    global count
    count += 1
    raise AssertionError("ранний сетевой запрос " + request.full_url)
urllib.request.urlopen = fake_urlopen
class Completed:
    returncode = 0
    stdout = b"signature"
def fake_run(*args, **kwargs):
    return Completed()
subprocess.run = fake_run
"""
            source = ws.BRANCH_CHECK.replace(
                "def read_pem(service):\n",
                'def read_pem(service):\n'
                '    return b"-----BEGIN PRIVATE KEY-----\\nFAKE\\n-----END PRIVATE KEY-----\\n"\n\n'
                'def _unused_read_pem(service):\n', 1)
            proc = subprocess.run(
                [sys.executable, "-I", "-S", "-c", stub + source, "abc"],
                capture_output=True, text=True, timeout=10,
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("UTC", proc.stderr)
            self.assertNotIn("ранний сетевой запрос", proc.stderr)


if __name__ == "__main__":
    unittest.main()
