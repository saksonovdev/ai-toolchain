"""Проверки восстановления без сети и доступа к рабочему журналу."""

import io
import json
import os
import subprocess
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import local_config
import recovery
import workspace as ws
from gh_api import TemporaryFailure


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(tmp.name)
        self.mock(local_config, "require_checkout")
        self.now = self.mock(recovery.time, "time")
        self.now.return_value = 100

    def mock(self, module, name):
        p = patch.object(module, name)
        self.addCleanup(p.stop)
        return p.start()

    def test_outage_and_restart(self):
        read = Mock(side_effect=[TemporaryFailure("сеть")] * 5 + ["ok", "ok"])
        with patch.object(sys, "stderr", new_callable=io.StringIO) as errors:
            for index, delay in enumerate((900, 1800, 3600, 3600, 3600), 1):
                deadline = self.now.return_value + delay
                result = recovery.check("main", read)
                self.assertEqual(result, dict(status="waiting", errors=index, until=deadline))
                self.now.return_value = deadline - 1
                self.assertEqual(recovery.check("main", read), result)
                self.assertEqual(read.call_count, index)
                self.now.return_value = deadline
            for _ in range(2):
                self.assertEqual(recovery.check("main", read), "ok")
            self.assertEqual(len(errors.getvalue().splitlines()), 2)

    def test_confirmed_rate_limit_uses_server_deadline(self):
        from gh_api import RateLimited
        read = Mock(side_effect=[RateLimited("лимит", self.now.return_value + 120), "ok"])
        result = recovery.check("scheduler", read)
        self.assertEqual(result, dict(status="waiting", errors=1,
                                      until=self.now.return_value + 120))
        self.now.return_value += 119
        self.assertEqual(recovery.check("scheduler", read), result)
        self.assertEqual(read.call_count, 1)
        self.now.return_value += 1
        self.assertEqual(recovery.check("scheduler", read), "ok")

    def test_independent_locks_and_closed_list(self):
        read = Mock(side_effect=TemporaryFailure("лимит", 5000))
        with ws.Store("availability-main").locked():
            with self.assertRaises(ws.Failure):
                recovery.check("main", read)
            self.assertEqual(recovery.check("issues", read)["until"], 5000)
        self.assertEqual(recovery.check("main", lambda: "ok"), "ok")
        with self.assertRaises(ws.Failure):
            recovery.check("issues; run", read)
        read.assert_called_once()

    def test_transport(self):
        client = object.__new__(ws.gh.GitHub)
        client.tls = object()
        with patch.object(ws.gh, "connection") as connect:
            conn = connect.return_value.__enter__.return_value
            response = conn.getresponse.return_value
            for status, headers, deadline in (
                (403, {}, None), (401, {}, None), (500, {}, 0),
                (503, {"Retry-After": "1000"}, 1100),
                (429, {"Retry-After": "Thu, 01 Jan 1970 01:00:00 GMT"}, 3600),
                (403, {"Retry-After": "1200", "X-RateLimit-Remaining": "0",
                       "X-RateLimit-Reset": "9000"}, 9000),
            ):
                response.status = status
                response.getheader.side_effect = headers.get
                with self.assertRaises(ws.Failure) as raised:
                    client.call("тест", "GET", "/test", None)
                self.assertEqual(getattr(raised.exception, "until", None), deadline)
            conn.getresponse.side_effect = TimeoutError
            with self.assertRaises(TemporaryFailure):
                client.call("тест", "GET", "/test", None)

    def test_diagnostics_only_read(self):
        self.mock(ws, "local_main")
        self.mock(ws, "binding").return_value = ({}, {})
        api = self.mock(ws, "api")
        read = self.mock(ws.flow.gh_issues, "run")
        read.return_value = [{}]
        with patch.dict(os.environ, CHECK="scheduler"), patch.object(os, "umask"):
            with self.assertRaises(ws.Failure):
                ws.main("diagnose")
            api.assert_not_called()
            os.environ["CHECK"] = "issues"
            self.assertEqual(ws.main("diagnose"), {"issues": 1})
            read.assert_called_once_with(api.return_value, "queue", {})
            os.environ["CHECK"] = "main"
            self.mock(ws, "verify").return_value = "abc"
            self.assertEqual(ws.main("diagnose"), {"sha": "abc"})
            self.assertFalse(ws.pending())

    def test_external_gate_across_processes(self):
        Path(".git").mkdir()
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
        stub = """
import io, json, time, subprocess, urllib.request, urllib.error
time.time = lambda: NOW
class Headers:
    def __init__(self, values):
        self.values = values
    def get(self, name):
        return self.values.get(name)
class Response:
    def __init__(self, url, status, body):
        self.url = url
        self.status = status
        self.headers = Headers({})
        self.payload = json.dumps(body).encode()
    def read(self, limit=-1):
        return self.payload
    def __enter__(self):
        return self
    def __exit__(self, *args):
        return False
def fake_urlopen(request, timeout=None):
    url = request.full_url if hasattr(request, "full_url") else request
    if url.endswith("/installation"):
        return Response(url, 200, {"id": 200, "app_id": 12, "repository_selection": "selected",
                                   "suspended_at": None,
                                   "permissions": {"metadata": "read", "contents": "read"},
                                   "account": {"login": "saksonovdev", "id": 226251363, "type": "User"}})
    if "/access_tokens" in url:
        return Response(url, 201, {"token": "ghs_test", "repository_selection": "selected",
                                   "permissions": {"metadata": "read", "contents": "read"}})
    if url.endswith("/branches/main"):
        with open("calls", "a") as out:
            out.write("x")
        if NOW < 21600:
            raise urllib.error.HTTPError(url, 503, "unavailable", {"Retry-After": "7200"}, None)
        return Response(url, 200, {"name": "main", "protected": True, "commit": {"sha": "abc"}})
    raise RuntimeError(url)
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
        messages = b""
        for now in (0, 900, 7200, 14400, 15300, 21600, 22500):
            cmd = [sys.executable, "-I", "-S", "-c",
                   f"NOW={now}\n" + stub + source, "abc"]
            result = subprocess.run(cmd, capture_output=True)
            self.assertEqual(result.returncode == 0, now >= 21600, result.stderr)
            messages += result.stderr
        self.assertEqual(Path("calls").read_text(), "xxxxx")
        self.assertEqual(messages.count("трёх ошибок".encode()), 1)
        self.assertEqual(messages.count("восстановлен".encode()), 1)

    def test_fast_refusal_only_for_reads(self):
        run = self.mock(subprocess, "run")
        run.return_value = Mock(returncode=1, stderr=b"connection refused")
        for _ in range(3):
            self.assertEqual(recovery.check("scheduler", lambda: ws.oc("get", "/"))["until"], 1000)
        run.assert_called_once()
        for verb, error in (("post", b"connection refused"), ("get", b"permission denied")):
            run.return_value.stderr = error
            with self.assertRaises(ws.Failure) as raised:
                ws.oc(verb, "/")
            self.assertNotIsInstance(raised.exception, TemporaryFailure)

    def test_retry_after_delivery(self):
        attempt = self.attempt()
        self.mock(ws, "local_main").return_value = attempt["base_sha"]
        self.mock(ws, "binding").return_value = ({}, {})
        self.mock(ws, "verify").return_value = attempt["base_sha"]
        client = Mock(repo_id=ws.REPO_ID)
        self.mock(ws, "api").side_effect = [TemporaryFailure("503", 2000), client, client]
        self.mock(ws, "configure").return_value = {"enabled": True, "status": "active"}
        self.mock(ws, "retry_issue").return_value = 77
        self.mock(ws.flow, "clean_main").return_value = attempt["base_sha"]
        self.mock(ws.flow.gh_issues, "run").return_value = {"snapshot": attempt["snapshot"], "issue": {"id": 77, "labels": []}}
        self.mock(ws.reconciliation, "confirm_merge").return_value = 8
        launch = self.mock(ws, "launch")
        notify = self.mock(ws, "notify")

        def wait(seconds):
            self.assertEqual(seconds, 1900)
            self.assertEqual(ws.pending(), attempt)
            launch.assert_not_called()
            self.now.return_value += seconds

        self.mock(ws.time, "sleep").side_effect = wait
        with patch.dict(os.environ, RETRY=attempt["attempt"]), patch.object(os, "umask"), \
                patch.object(ws, "spec_version", return_value="d" * 64), \
                patch.object(ws.spec_agent, "status", return_value="ready"):
            self.assertEqual(ws.main("run")["status"], "completed")
        launch.assert_called_once()
        notify.assert_not_called()
        self.assertIsNone(ws.pending())

    def attempt(self):
        state = dict(status="pending", repo_id=ws.REPO_ID, issue=7, attempt="a" * 32,
                     snapshot="b" * 64, base_sha="c" * 40)
        store = ws.Store("github-dispatch")
        with store.locked() as lock:
            ws.flow.save(store, lock, None, state)
            with self.assertRaises(ws.Failure):
                ws.confirm_stop()
        with patch.object(ws, "confirm") as confirm:
            ws.confirm_stop()
            confirm.assert_called_once_with(unittest.mock.ANY, "stopped-before-write " + state["attempt"])
        return dict(state, retry=True)

    def test_one_worker_even_after_lost_response(self):
        attempt = self.attempt()
        api = Mock(repo_id=ws.REPO_ID)
        self.mock(ws.flow, "clean_main").return_value = attempt["base_sha"]
        launches = []

        def run():
            ws.flow.handle(api, "implement-issue", {}, launch=launch, retry=lambda *_: 77)

        def launch(active):
            launches.append(active)
            with self.assertRaises(ws.Failure):
                run()
            raise TimeoutError

        for _ in range(2):
            with self.assertRaises(ws.Failure):
                run()
        self.assertEqual(launches, [ws.pending()])
        self.assertNotEqual(ws.pending()["attempt"], attempt["attempt"])
        self.assertNotIn("retry", ws.pending())

    def test_recheck(self):
        attempt = self.attempt()
        api = Mock(repo_id=ws.REPO_ID, approvers=[])
        api.pages.return_value = []
        self.mock(ws, "binding").return_value = ({}, {"repo_id": ws.REPO_ID})
        self.mock(ws, "verify").return_value = attempt["base_sha"]
        self.mock(ws, "retry_target")
        view = dict(snapshot=attempt["snapshot"], linked=[], pulls=[],
                    issue=dict(number=7, state="open", id=77, labels=[]))
        read = self.mock(ws.flow.gh_issues, "run")
        read.return_value = view
        for paused, fresh, pause, resume in (
                (True, ["rocket"], None, []), (False, [], None, []),
                (False, ["rocket"], "now", [])):
            view["admission"] = dict(paused=paused, fresh=fresh, pause_at=pause, fresh_resume=resume)
            with self.assertRaises(ws.Failure):
                ws.retry_issue(api, attempt, attempt["attempt"])
        view["admission"]["fresh_resume"] = ["rocket"]
        self.assertEqual(ws.retry_issue(api, attempt, attempt["attempt"]), 77)
        for changed in (dict(snapshot="d" * 64), dict(pulls=[{}]), dict(linked=[8])):
            read.return_value = dict(view, **changed)
            with self.assertRaises(ws.Failure):
                ws.retry_issue(api, attempt, attempt["attempt"])

    def test_lost_notification_response(self):
        state = {"enabled": True}
        client = Mock()
        client.pages.return_value = []
        self.mock(ws.flow.gh_issues, "run").return_value = []
        self.mock(ws, "pending").return_value = None
        notify = self.mock(ws, "notify")
        notify.side_effect = TimeoutError
        saved = []
        with self.assertRaises(TimeoutError):
            ws.tick(client, state, "abc", lambda: saved.append(state.copy()))
        self.assertEqual(saved, [{"enabled": True, "sending": "PlanAgent"}])
        store = ws.Store("workspace")
        with store.locked() as lock:
            ws.flow.save(store, lock, None, dict(saved[0], root=str(ws.ROOT), repo_id=ws.REPO_ID))
        with patch.object(ws, "ROLES", ()), patch.object(ws, "timer", return_value={"id": "t", "status": "active"}):
            with self.assertRaises(ws.Failure):
                ws.configure("tick", client, "abc")
        notify.assert_called_once()
