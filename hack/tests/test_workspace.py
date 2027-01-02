"""Настройка в чистом Git без доступа к GitHub, OpenCode и Keychain."""

from contextlib import ExitStack
import io
import os
import json
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import local_config as local
import workspace as ws


class SessionApiTest(unittest.TestCase):
    @patch.object(ws.subprocess, "run")
    def test_patch_without_body_requires_readback(self, run):
        state = {"Scheduler": "ses_old"}
        old = dict(id="ses_old", title="ai-toolchain · Scheduler", time={},
                   location=dict(directory=str(ws.ROOT)))
        new = dict(old, title=ws.titles("Scheduler")[0])
        path = "/api/session/ses_old"

        def response(cmd, **kwargs):
            method, url = cmd[2:4]
            if method == "patch":
                self.assertEqual((url, json.loads(cmd[-1])), (path, {"title": new["title"]}))
                return Mock(returncode=0, stdout=b"")
            self.assertEqual(method, "get")
            if url == path:
                data = next(reads)
            elif url == ws.AUTOMATION:
                data = []
            else:
                data = [old] if url.endswith("%20Scheduler") else []
            return Mock(returncode=0, stdout=json.dumps(dict(data=data, cursor={"next": None})))

        run.side_effect = response
        for result in (old, dict(new, id="ses_other"), dict(new, location={}), new):
            reads = iter([old, result])
            if result == new:
                ws.sessions(state, Mock(), roles=())
            else:
                with self.assertRaises(ws.Failure):
                    ws.sessions(state, Mock(), roles=())
            self.assertEqual(run.call_args.args[0][2:], ["get", path])

    @patch.object(ws.subprocess, "run")
    def test_conflict_after_archived_page(self, run):
        title = ws.titles("Scheduler")[0]
        archived = dict(title=title, time={"archived": 1})
        active = dict(title=title, time={}, id="ses_other")

        def response(cmd, **kwargs):
            self.assertEqual(cmd[2], "get")
            if "cursor=" in cmd[3]:
                self.assertEqual(cmd[3], "/api/session?cursor=a%2Fb%2B")
                data, token = [active], None
            else:
                data, token = [archived] * 50, "a/b+"
            return Mock(returncode=0, stdout=json.dumps(dict(data=data, cursor={"next": token})))

        run.side_effect = response
        with self.assertRaisesRegex(ws.Failure, "вне манифеста"):
            ws.sessions({}, Mock())
        self.assertEqual(run.call_count, 2 * len(ws.titles("Scheduler")))


class WorkspaceTest(unittest.TestCase):
    def setUp(self):
        self.state = {"enabled": False}
        self.entries = []
        self.roles = {}
        self.calls = []
        api = patch.object(ws, "oc", side_effect=self.oc)
        api.start()
        self.addCleanup(api.stop)

    def oc(self, method, path, body=None):
        if path.endswith("/prompt"):
            self.assertIn("docs/agents/autodev.md", body["text"])
            self.assertIn("Личный gh запрещён", body["text"])
        self.calls.append((method, path))
        if path.startswith("/api/session?"):
            from urllib.parse import unquote
            return [s for s in self.roles.values() if unquote(path.split("=")[1]) in s["title"]]
        if method == "patch":
            item = self.roles[path.split("/")[-1]]
            item.update(body)
            return item
        if path == "/api/session":
            key = "ses_" + str(len(self.roles))
            self.roles[key] = dict(body, id=key, time={})
            return self.roles[key]
        if path.startswith("/api/session/") and method == "get":
            return self.roles[path.split("/")[-1]]
        if path == ws.AUTOMATION:
            if method == "get":
                return self.entries
            self.entries.append(dict(body, id="aut_123", status="active"))
            return self.entries[0]
        if method == "post" and path.startswith(ws.AUTOMATION + "/"):
            ident, _, action = path[len(ws.AUTOMATION) + 1:].partition("/")
            item = next(entry for entry in self.entries if entry["id"] == ident)
            if action == "pause":
                item["status"] = "paused"
            elif action == "resume":
                item["status"] = "active"
            return item
        return {}

    def test_timer_checks_github_before_cli(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve()
            env = {"PATH": "/usr/bin:/bin", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}
            subprocess.run(["git", "init", "-q", "-b", "main"], cwd=root, env=env, check=True)
            (root / ".gitignore").write_text("/.local/\n", encoding="utf-8")
            script = root / "hack/scripts/python-cli.sh"
            script.parent.mkdir(parents=True)
            script.write_text("touch called\n")
            for directory in (root / ".local", root / ".local/config", root / ".local/config/github"):
                directory.mkdir(mode=0o700, exist_ok=True)
            manifest = root / ".local/config/github/manifest.json"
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
            }))
            manifest.chmod(0o600)
            subprocess.run(["git", "add", "."], cwd=root, env=env, check=True)
            subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=t@example.com",
                            "commit", "-qm", "test"], cwd=root, env=env, check=True)
            sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, env=env, text=True).strip()
            for remote, protected, ok in [("0" * 40, True, False), (sha, False, False), (sha, True, True)]:
                stub = f"""import io, json, subprocess, urllib.request
class Headers:
    def __init__(self, values):
        self.values = values
    def get(self, name):
        return self.values.get(name)
class Response:
    def __init__(self, url, status, body):
        self.url = url
        self.status = status
        self.headers = Headers({{"X-RateLimit-Remaining": "40", "X-RateLimit-Limit": "60",
                              "X-RateLimit-Reset": str(int(__import__('time').time()) + 3600)}})
        self.payload = json.dumps(body).encode()
    def read(self, limit=-1):
        return self.payload
    def __enter__(self):
        return self
    def __exit__(self, *args):
        return False
responses = [
    Response("https://api.github.com/repos/saksonovdev/ai-toolchain/installation", 200,
             {{"id": 200, "app_id": 12, "repository_selection": "selected", "suspended_at": None,
               "permissions": {{"metadata": "read", "contents": "read"}},
               "account": {{"login": "saksonovdev", "id": 226251363, "type": "User"}}}}),
    Response("https://api.github.com/app/installations/200/access_tokens", 201,
             {{"token": "ghs_test", "permissions": {{"metadata": "read", "contents": "read"}},
               "repository_selection": "selected"}}),
    Response("https://api.github.com/repos/saksonovdev/ai-toolchain/branches/main", 200,
             {{"name": "main", "protected": {str(protected)},
               "commit": {{"sha": "{remote}"}}}}),
]
def fake_urlopen(request, timeout=None):
    url = request.full_url if hasattr(request, "full_url") else request
    response = responses.pop(0)
    return response
urllib.request.urlopen = fake_urlopen
class Completed:
    returncode = 0
    stdout = b"signature"
def fake_run(*args, **kwargs):
    return Completed()
subprocess.run = fake_run
"""
                source = ws.BRANCH_CHECK
                source = source.replace(
                    "def read_pem(service):\n",
                    'def read_pem(service):\n'
                    '    return b"-----BEGIN PRIVATE KEY-----\\nFAKE\\n-----END PRIVATE KEY-----\\n"\n\n'
                    'def _unused_read_pem(service):\n', 1)
                source = stub + source
                with patch.object(ws, "ROOT", root), patch.object(ws, "BRANCH_CHECK", source):
                    command = ws.action()["command"]
                result = subprocess.run(["/bin/sh", "-c", command], env=env, capture_output=True)
                self.assertEqual(result.returncode == 0, ok, result.stderr)
                self.assertEqual((root / "called").exists(), ok)

    @patch.object(ws, "pending", return_value=None)
    @patch.object(ws.flow, "read_state", return_value=(None, None))
    def test_tick_without_candidates_fits_budget(self, read_state, pending):
        issues = [dict(number=n, state="open", labels=[], reactions={"rocket": 0})
                  for n in range(1, 54)]
        for n in (28, 44):
            issues[n - 1].update(labels=[{"name": "agent:paused"}], reactions={"rocket": 1})
        api = Mock(repo=ws.REPO, repo_id=ws.REPO_ID)
        api.pages.side_effect = lambda path: [] if path.endswith("/releases") else issues
        self.state.update(enabled=True, last_main="abc")
        elapsed_ms = 0

        def inspect(client, data):
            nonlocal elapsed_ms
            elapsed_ms += 5 * 700
            if elapsed_ms > 180_000:
                raise TimeoutError
            return dict(issue=issues[data["issue"] - 1], admission=dict(paused=False, fresh=[]))

        with patch.object(ws.flow.gh_issues, "inspect_issue", side_effect=inspect) as detail:
            self.assertEqual(ws.tick(api, self.state, "abc"), "empty")
        detail.assert_not_called()
        self.assertEqual([c.args[0] for c in api.pages.call_args_list if "/issues?" in c.args[0]],
                         [f"/repos/{ws.REPO}/issues?state=open"])

    @patch.object(ws, "pending", return_value=None)
    @patch.object(ws.flow, "read_state", return_value=(None, None))
    def test_selection_timeout_after_main_notifications(self, read_state, pending):
        self.state.update(enabled=True, last_main="old")
        saved = {}
        api = Mock(repo=ws.REPO, repo_id=ws.REPO_ID)
        issues = [dict(number=1, state="open", labels=[], reactions={"rocket": 1})]
        api.pages.side_effect = lambda path: [] if path.endswith("/releases") else issues

        def save():
            saved.clear()
            saved.update(self.state)

        with patch.object(ws, "notify") as notify, \
                patch.object(ws, "spec_gate", return_value="ready"), \
                patch.object(ws.flow.gh_issues, "inspect_issue", side_effect=TimeoutError) as inspect:
            with self.assertRaises(TimeoutError):
                ws.tick(api, self.state, "abc", save)
            self.assertEqual(saved.get("last_main"), "abc")
            self.assertNotIn("sending", saved)
            self.state = saved.copy()
            issues.append(dict(number=2, id=22, state="open", labels=[{"name": "agent:ready"}],
                               reactions={"rocket": 0}))
            inspect.side_effect = [
                dict(issue=issues[0], admission=dict(paused=False, fresh=[])),
                dict(issue=issues[1], admission=dict(paused=False, fresh=["agent:ready"]),
                     repo_id=ws.REPO_ID, snapshot="a" * 64, linked=[]),
            ]
            self.assertEqual(ws.tick(api, self.state, "abc", save), "scheduled")
            self.assertEqual([c.args[1]["issue"] for c in inspect.call_args_list], [1, 1, 2])
            self.assertEqual([c.args[1] for c in notify.call_args_list],
                             ["PlanAgent", "ReleaseAgent", "Scheduler"])
            plan = notify.call_args_list[0].args[2]
            for required in ("тип", "область", "приоритет", "этап выпуска",
                             "обоснование", "источник приоритета",
                             "принятая опубликованная доска", "GH_BACKGROUND=1",
                             "gh:issue:preview", "вывод не является допуском"):
                self.assertIn(required, plan)

    def test_incomplete_reactions_require_full_inspection(self):
        for reactions in (None, {}, {"rocket": False}, {"rocket": "0"}, {"rocket": -1}):
            with self.subTest(reactions=reactions):
                self.assertTrue(ws.flow.may_have_approval(dict(labels=[], reactions=reactions)))
        self.assertTrue(ws.flow.may_have_approval(dict(labels=[{"name": "Agent:Ready"}],
                                                      reactions={"rocket": 0})))
        self.assertFalse(ws.flow.may_have_approval(dict(labels=[{"name": "agent:ready"},
                                                                {"name": "agent:paused"}])))

    def test_setup_twice_and_conflict(self):
        for _ in range(2):
            ws.sessions(self.state, Mock())
            ws.timer(self.state, create=True)
        self.assertEqual(len(self.entries), 1)
        self.assertEqual(len(self.roles), 4)
        self.assertEqual([s["title"].split(" · ", 1)[1] for s in self.roles.values()],
                         ["ScheduleAgent · основная очередь", "PlanAgent", "ReleaseAgent",
                          "SpecAgent"])
        self.assertFalse(self.state["enabled"])
        self.entries.append(self.entries[0])
        with self.assertRaises(ws.Failure):
            ws.timer(self.state, create=True)

    def test_migration_resumes_by_id(self):
        from copy import deepcopy
        ws.sessions(self.state, Mock())
        ws.timer(self.state, create=True)
        for role in ws.DISPLAY:
            key = self.state.setdefault(role, "ses_" + role)
            self.roles[key] = dict(id=key, title="ai-toolchain · " + role, time={},
                                   location=dict(directory=str(ws.ROOT)), history=["prior"])
        self.state.update(enabled=True, sending="Scheduler", retry_sent="a" * 32,
                          maintenance_sending="MaintenanceScheduler")
        before = deepcopy((self.state, self.entries))
        save = Mock()

        def interrupted(method, path, body=None):
            item = self.oc(method, path, body)
            if method == "patch":
                raise ws.Failure("Обрыв")
            return item

        with patch.object(ws, "oc", side_effect=interrupted), self.assertRaisesRegex(ws.Failure, "Обрыв"):
            ws.sessions(self.state, save)
        for _ in range(2):
            ws.sessions(self.state, save)
        self.assertEqual(before, (self.state, self.entries))
        save.assert_not_called()
        self.assertEqual(sum(m == "patch" for m, _ in self.calls),
                         sum(role != name for role, name in ws.DISPLAY.items()))
        for role, name in ws.DISPLAY.items():
            item = self.roles[self.state[role]]
            self.assertEqual(item["title"], "ai-toolchain · " + name)
            self.assertEqual(item["history"], ["prior"])

    def test_migration_from_previous_display_titles(self):
        from copy import deepcopy
        ws.sessions(self.state, Mock())
        ws.timer(self.state, create=True)
        previous = {"Scheduler": "SchedulerAgent · основная очередь",
                    "MaintenanceScheduler": "SchedulerAgent · обслуживание"}
        for role, name in previous.items():
            key = self.state.setdefault(role, "ses_" + role)
            self.roles[key] = dict(id=key, title="ai-toolchain · " + name, time={},
                                   location=dict(directory=str(ws.ROOT)), history=["prior"])
        self.state.update(enabled=True, sending="Scheduler")
        before = deepcopy((self.state, self.entries))
        ws.sessions(self.state, Mock())
        ws.sessions(self.state, Mock())
        self.assertEqual(before, (self.state, self.entries))
        for role, name in previous.items():
            item = self.roles[self.state[role]]
            self.assertEqual(item["id"], before[0][role])
            self.assertEqual(item["title"], "ai-toolchain · " + ws.DISPLAY[role])
            self.assertEqual(item["history"], ["prior"])
            self.assertNotEqual(item["title"], "ai-toolchain · " + name)

    def test_conflicting_previous_title_blocks_migration(self):
        ws.sessions(self.state, Mock())
        self.roles["ses_other"] = dict(
            id="ses_other", title="ai-toolchain · SchedulerAgent · основная очередь",
            time={}, location=dict(directory=str(ws.ROOT)))
        self.calls.clear()
        with self.assertRaisesRegex(ws.Failure, "Неоднозначная"):
            ws.sessions(self.state, Mock())
        self.assertTrue(all(m == "get" for m, _ in self.calls))

    def test_orphan_stops_before_first_creation(self):
        for name in ("CodeReviewAgent", "ReviewAgent", "MaintenanceScheduler",
                     "ScheduleAgent · основная очередь",
                     "SchedulerAgent · основная очередь", "ScheduleAgent · обслуживание",
                     "SchedulerAgent · обслуживание"):
            self.roles["ses_other"] = dict(title="ai-toolchain · " + name, time={})
            with self.assertRaisesRegex(ws.Failure, "вне манифеста"):
                ws.sessions(self.state, Mock())
        self.assertTrue(all(m == "get" for m, _ in self.calls))

    def test_timer_action_uses_workspace_interpreter(self):
        command = ws.action()["command"]
        self.assertIn(shlex.quote(sys.executable) + " -I -S -c ", command)
        self.assertNotIn("/usr/bin/python3 -I -S -c ", command)
        self.assertIn("/usr/bin/python3 -I -S -c ", ws.action(previous=True)["command"])

    def test_conflicting_titles_block_timer(self):
        ws.sessions(self.state, Mock())
        self.roles["ses_other"] = dict(self.roles["ses_0"], id="ses_other",
                                       title="ai-toolchain · Scheduler")
        self.calls.clear()
        with self.assertRaisesRegex(ws.Failure, "Неоднозначная"):
            ws.sessions(self.state, Mock())
        self.assertTrue(all(m == "get" for m, _ in self.calls))

    def test_b2_action_requires_exact_source_and_shell(self):
        ws.sessions(self.state, Mock())
        item = ws.timer(self.state, create=True)
        with patch.object(ws, "BRANCH_CHECK", "print('old')"):
            old = ws.action()
            digest = ws.hashlib.sha256(shlex.quote(ws.BRANCH_CHECK).encode()).hexdigest()
        with patch.object(ws, "B2_CHECK_SHA256", digest), patch.object(sys, "stderr", io.StringIO()) as log:
            item["action"] = old
            self.assertEqual(ws.timer(self.state)["id"], self.state["timer"])
            self.assertIn("завысить остаток", log.getvalue())
            for command in (old["command"] + " ", old["command"].replace("print(", "exec(")):
                item["action"] = dict(old, command=command)
                self.assertRaises(ws.Failure, ws.timer, self.state)

    def test_legacy_action_migration(self):
        ws.sessions(self.state, Mock())
        item = ws.timer(self.state, create=True)
        for action in (ws.action(legacy=True), ws.action(previous=True)):
            with self.subTest(action=action["command"][:40]):
                item["action"] = action
                with patch.object(sys, "stderr") as warnings:
                    ws.timer(self.state)
                    self.assertTrue(warnings.write.called)
                item["action"]["command"] += " "
                with self.assertRaises(ws.Failure):
                    ws.timer(self.state)
        old_current = {"type": "shell", "command": ws.action()["command"].replace(
            shlex.quote(sys.executable), "/usr/bin/python3", 1)}
        if old_current["command"] != ws.action()["command"]:
            item["action"] = old_current
            with patch.object(sys, "stderr") as warnings:
                ws.timer(self.state)
                self.assertTrue(warnings.write.called)
        item["action"] = ws.action()
        self.assertEqual(ws.timer(self.state)["id"], self.state["timer"])

    @patch.object(ws.flow.gh_issues, "run", return_value=[{"number": 7}])
    @patch.object(ws.flow, "select", return_value=({"issue": 7}, 12))
    @patch.object(ws, "pending")
    def test_monitor_pending_and_start(self, pending, select, queue):
        ws.sessions(self.state, Mock())
        ws.timer(self.state, create=True)
        api = Mock()
        api.pages.return_value = []
        pending.return_value = None
        with patch.object(ws.flow, "AUTODEV_RULES", Path("missing")):
            self.assertRaises(ws.Failure, ws.tick, api, self.state, "abc")
        self.assertNotIn("sending", self.state)
        self.assertFalse(any(p.endswith("/prompt") for m, p in self.calls))
        self.assertEqual(ws.tick(api, self.state, "abc"), "monitor")
        self.state["enabled"] = True
        pending.return_value = {"status": "pending"}
        self.assertEqual(ws.tick(api, self.state, "abc"), "pending")
        select.assert_not_called()
        pending.return_value = None
        with patch.object(ws, "spec_gate", return_value="ready"):
            self.assertEqual(ws.tick(api, self.state, "abc"), "scheduled")
        self.assertEqual(len([p for m, p in self.calls if p.endswith("/prompt")]), 3)
        queue.return_value = []
        self.assertEqual(ws.tick(api, self.state, "abc"), "empty")
        api.pages.return_value = [dict(tag_name="v0.1.0", draft=False, prerelease=False, published_at="now")]
        self.assertEqual(ws.tick(api, self.state, "abc"), "finished")
        self.assertFalse(self.state["enabled"])

    @unittest.skipUnless(sys.platform == "darwin", "Хранилище использует ACL macOS")
    def setup_status(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(tmp.name)
        subprocess.run(["git", "init", "-q"], check=True,
                       env={"PATH": "/usr/bin:/bin", "GIT_CONFIG_GLOBAL": "/dev/null",
                            "GIT_CONFIG_NOSYSTEM": "1"})
        Path(".gitignore").write_text("/.local/\n")
        trees = patch.object(ws, "TREES", Path.cwd() / "trees")
        trees.start()
        self.addCleanup(trees.stop)
        ws.configure("sessions", None, "abc")
        ws.configure("monitor", None, "abc")
        self.calls.clear()
        return ws.Store("workspace")

    def dual_workspace(self):
        store = self.setup_status()
        client = Mock(approvers=[])
        client.repo_id = ws.REPO_ID
        client.pages.return_value = []
        with patch.object(ws, "confirm"), patch.object(ws, "pending", return_value=None):
            ws.configure("start", client, "abc")
        return store, client

    def test_stop_old_manifest_without_spec_agent(self):
        store = self.setup_status()
        with store.locked() as lock:
            state, previous = store.snapshot()
            ws.flow.save(store, lock, previous,
                         {key: value for key, value in state.items() if key != "SpecAgent"})
        result = ws.configure("stop", None, "abc")
        self.assertFalse(result["enabled"])
        self.assertEqual(self.entries[0]["status"], "paused")

    def test_busy_workspace_before_reservation(self):
        store, client = self.dual_workspace()
        with patch.object(ws, "confirm"):
            ws.configure("maintenance", client, "abc")
        issue = dict(id=88, number=8, title="Проверка", body="Цель",
                     labels=[dict(name="agent:maintenance")])
        selected = dict(issue=8, snapshot="b" * 64)
        with ExitStack() as stack:
            def select(*args, **kwargs):
                stack.enter_context(store.locked())
                return selected, 88

            with patch.object(ws, "api", return_value=client), patch.object(ws, "verify", return_value="abc"), \
                    patch.object(ws.flow, "clean_main", return_value="abc"), \
                    patch.object(ws, "spec_gate", return_value="ready"), \
                    patch.object(ws, "spec_version", return_value="a" * 64), \
                    patch.object(ws.spec_agent, "status", return_value="ready"), \
                    patch.object(ws.flow, "select", side_effect=select), \
                    patch.object(ws.flow.gh_issues, "run", return_value=dict(selected, issue=issue)), \
                    patch.object(ws, "launch") as launch:
                with self.assertRaisesRegex(ws.Failure, "workspace занято"):
                    ws.online("run", {}, {}, "abc", "maintenance")
                launch.assert_not_called()
                self.assertIsNone(ws.pending("maintenance"))
                self.assertIsNone(ws.pending())

    def test_incomplete_maintenance_response_still_runs_primary(self):
        store, client = self.dual_workspace()
        with patch.object(ws, "confirm"):
            ws.configure("maintenance", client, "abc")
        role = store.snapshot()[0]["MaintenanceScheduler"]
        del self.roles[role]["location"]
        with patch.object(ws, "api", return_value=client), patch.object(ws, "verify", return_value="abc"), \
                patch.object(ws, "tick", return_value="empty") as tick, \
                self.assertRaisesRegex(ws.Failure, "maintenance: .*MaintenanceScheduler"):
            ws.tick_queues({}, {}, "abc")
        tick.assert_called_once()
        self.assertEqual(tick.call_args.args[-1], "primary")

    def test_maintenance_with_pending_and_failed_primary_delivery(self):
        store, client = self.dual_workspace()
        primary = ws.flow.dispatch("primary")
        row = dict(status="pending", repo_id=ws.REPO_ID, issue=7, attempt="a" * 32,
                   snapshot="b" * 64, base_sha="c" * 40)
        with primary.locked() as lock:
            ws.flow.save(primary, lock, primary.snapshot()[1], row)
            with patch.object(ws, "confirm"):
                ws.configure("maintenance", client, "abc")
                self.assertRaises(ws.Failure, ws.configure, "maintenance", client, "abc")
        self.assertEqual(len(self.entries), 1)
        state = ws.automation_status(store)
        self.assertEqual(state["attempt"], row)
        self.assertEqual(state["maintenance"], "idle")
        self.assertNotEqual(state["Scheduler"], state["MaintenanceScheduler"])
        with store.locked() as lock:
            saved, previous = store.snapshot()
            ws.flow.save(store, lock, previous, dict(saved, sending="Scheduler"))
        for role in ("Scheduler", "MaintenanceScheduler"):
            self.roles[saved[role]]["title"] = "ai-toolchain · " + role
        before = store.snapshot()[0]
        for _ in range(2):
            ws.configure("sessions", client, "abc")
        self.assertEqual(store.snapshot()[0], before)
        self.assertEqual(ws.pending(), row)
        self.assertEqual(len(self.entries), 1)
        with patch.object(ws, "api", return_value=client), patch.object(ws, "verify", return_value="abc"), \
                patch.object(ws.flow.gh_issues, "run", return_value=[{}]), \
                patch.object(ws.flow, "select", return_value=({"issue": 8}, 88)), \
                patch.object(ws, "spec_gate", return_value="ready"), \
                patch.object(ws, "notify") as notify, self.assertRaisesRegex(ws.Failure, "primary:"):
            ws.tick_queues({}, {}, "abc")
        notify.assert_called_once()
        self.assertEqual(notify.call_args.args[1], "MaintenanceScheduler")
        self.assertIn("issue:run LANE=maintenance", notify.call_args.args[2])
        self.assertEqual(ws.pending(), row)
        self.assertEqual(store.snapshot()[0]["sending"], "Scheduler")
        Path(".local/config/github-main-update/manifest.json").unlink()
        self.assertRaisesRegex(ws.Failure, "Утрачен журнал", ws.automation_status, store)

    def test_restored_task_visible_without_redelivery(self):
        self.setup_status()
        attempt = dict(issue=7, attempt="a" * 32)
        with patch.object(ws, "pending", side_effect=[None, attempt, attempt]), \
                patch.object(ws, "tick", return_value="restored") as tick, \
                patch.object(ws.diagnostics, "worker", return_value=({"status": "idle"}, {"status": "unknown"})), \
                patch.object(ws, "notify") as notify:
            result = ws.configure("tick", None, "abc")
            self.assertEqual(result["step"], "restored")
            self.assertEqual(result["task"], dict(issue=7, status="in-progress"))
            self.assertEqual(result["worker"]["status"], "idle")
            self.assertEqual(ws.configure("status", None, "abc")["task"], result["task"])
            tick.assert_called_once()
            notify.assert_not_called()

    def test_status_then_tick(self):
        self.setup_status()
        calls = []

        def intersect(method, path):
            if not calls:
                calls.append(path)
                ws.configure("tick", None, "abc")
            return self.oc(method, path)

        with patch.object(ws, "oc", side_effect=intersect), \
                patch.object(ws, "tick", side_effect=lambda c, state, sha, save, lane: state.update(last_main=sha)):
            result = ws.configure("status", None, "abc")
        self.assertEqual(result["last_main"], "abc")
        self.assertEqual(self.calls.count(("get", ws.AUTOMATION)), 3)

    def test_tick_then_status_and_second_writer(self):
        store = self.setup_status()

        def intersect(client, state, sha, save, lane):
            before = store.snapshot()
            self.assertEqual(ws.configure("status", None, sha)["attempt"], "idle")
            self.assertEqual(store.snapshot(), before)
            for command in ("tick", "preflight"):
                with self.assertRaisesRegex(ws.Failure, "Хранилище workspace занято") as error:
                    ws.configure(command, None, sha)
                self.assertNotIn("/", str(error.exception))
            return "monitor"

        with patch.object(ws, "tick", side_effect=intersect) as tick:
            self.assertEqual(ws.configure("tick", None, "abc")["status"], "monitor")
            tick.assert_called_once()
        self.assertTrue(all(method == "get" for method, _ in self.calls))

    def test_status_rejects_unstable_snapshot(self):
        store = self.setup_status()

        def replace():
            with store.locked() as lock:
                state, previous = store.snapshot()
                ws.flow.save(store, lock, previous, state)

        with patch.object(ws, "pending", side_effect=replace) as pending:
            with self.assertRaisesRegex(ws.Failure, "Повторите чтение"):
                ws.configure("status", None, "abc")
            self.assertEqual(pending.call_count, 2)

    def test_replace_during_status_reads(self):
        self.setup_status()
        manifest = Path(".local/config/workspace/manifest.json")
        unchanged = local.unchanged
        checked = local.checked

        def replace():
            nonlocal reads
            reads += 1
            if reads in replacements:
                replacement = manifest.with_suffix(".new")
                shutil.copy(manifest, replacement)
                replacement.replace(manifest)

        def before_stat(fd, **kwargs):
            if "manifest_parent" in kwargs:
                replace()
            return checked(fd, **kwargs)

        def after_read(parent, name, info):
            if name == local.MANIFEST:
                replace()
            unchanged(parent, name, info)

        cases = [({1}, 3, 1), ({2}, 4, 2), ({1, 2}, 2, 0), ({2, 4}, 4, 2)]
        for target, intersect in [("checked", before_stat), ("unchanged", after_read)]:
            for replacements, expected, checks in cases:
                with self.subTest(target=target, replacements=replacements), patch.object(local, target, intersect):
                    reads = 0
                    self.calls.clear()
                    if len(replacements) == 1:
                        self.assertEqual(ws.configure("status", None, "abc")["status"], "active")
                    else:
                        with self.assertRaisesRegex(ws.Failure, "Повторите чтение"):
                            ws.configure("status", None, "abc")
                    self.assertEqual(reads, expected)
                    self.assertEqual(self.calls.count(("get", ws.AUTOMATION)), checks)

    def test_status_rejects_removal_without_replacement(self):
        self.setup_status()
        checked = local.checked

        def remove(fd, **kwargs):
            if "manifest_parent" in kwargs:
                Path(".local/config/workspace/manifest.json").unlink()
            return checked(fd, **kwargs)

        with patch.object(local, "checked", remove), self.assertRaisesRegex(ws.Failure, "файл удалён"):
            ws.configure("status", None, "abc")

    def test_status_rejects_invalid_manifest_without_retry(self):
        store = self.setup_status()
        manifest = Path(".local/config/workspace/manifest.json")
        state = store.snapshot()[0]
        for mode, data in [(0o644, local.encode(state)), (0o600, b"{"),
                           (0o600, local.encode(dict(state, repo_id=0)))]:
            manifest.write_bytes(data)
            manifest.chmod(mode)
            with self.subTest(mode=mode), patch.object(ws, "Store", return_value=store), \
                    patch.object(store, "snapshot", wraps=store.snapshot) as snapshot:
                with self.assertRaises(ws.Failure):
                    ws.configure("status", None, "abc")
                snapshot.assert_called_once()
        manifest.write_bytes(local.encode(state))
        os.link(manifest, manifest.with_suffix(".link"))
        with patch.object(ws, "Store", return_value=store), \
                patch.object(store, "snapshot", wraps=store.snapshot) as snapshot:
            with self.assertRaisesRegex(ws.Failure, "дополнительных ссылок"):
                ws.configure("status", None, "abc")
            snapshot.assert_called_once()
        self.assertFalse(self.calls)

    def test_status_checks_without_creating_lock(self):
        store = self.setup_status()
        lock = Path(".local/config/workspace/manifest.json.lock")
        lock.unlink()
        before = store.snapshot()
        self.assertEqual(ws.configure("status", None, "abc")["status"], "active")
        with patch.object(ws, "pending", side_effect=ws.Failure("журнал")):
            with self.assertRaisesRegex(ws.Failure, "журнал"):
                ws.configure("status", None, "abc")
        with patch.dict(self.entries[0], sessionID="other"), self.assertRaises(ws.Failure):
            ws.configure("status", None, "abc")
        with patch.dict(self.roles["ses_0"], title="other"), self.assertRaises(ws.Failure):
            ws.configure("status", None, "abc")
        with patch.object(ws, "ROOT", Path.cwd()), self.assertRaises(ws.Failure):
            ws.configure("status", None, "abc")
        self.assertEqual(before, store.snapshot())
        self.assertFalse(lock.exists())
        self.assertTrue(all(method == "get" for method, _ in self.calls))

    def test_real_worktree(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve() / "one clone"
        root.mkdir()
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(root)
        trees = root.parent / "trees"
        trees.mkdir()

        def git(*args):
            return subprocess.check_output(["git", *args], text=True,
                                           env={"PATH": "/usr/bin:/bin", "GIT_CONFIG_GLOBAL": "/dev/null",
                                                "GIT_CONFIG_NOSYSTEM": "1"}).strip()

        git("init", "-q", "-b", "main")
        git("remote", "add", "origin", "https://github.com/" + ws.REPO + ".git")
        (root / ".gitignore").write_text("/.local/\n")
        git("add", ".gitignore")
        git("-c", "user.name=Tester", "-c", "user.email=test@example.com", "commit", "-qm", "test")
        sha = git("rev-parse", "HEAD")
        git("update-ref", "refs/remotes/origin/main", sha)
        cfg = {"test": True}
        state = {"issue": 7, "base_sha": sha}
        with patch.object(ws, "ROOT", root), patch.object(ws, "TREES", trees), \
                patch.object(ws, "binding", return_value=(cfg, {})), patch.object(ws.flow, "worker") as worker:
            ws.launch(state, cfg)
            worker.assert_called_once()
            self.assertEqual(ws.local_main(), sha)
            self.assertEqual(git("-C", str(trees / "ai-7"), "branch", "--show-current"), "ai/7")
            self.assertTrue((trees / "ai-7/.local/config/github/manifest.json").is_file())
            self.assertFalse((trees / "ai-7/.local/config/github-dispatch").exists())
            with self.assertRaises(ws.Failure):
                ws.launch(state, cfg)
            ws.launch(state, cfg, reuse=True)
            self.assertEqual(worker.call_count, 2)
            (trees / "ai-7/changed").touch()
            with self.assertRaises(ws.Failure):
                ws.launch(state, cfg, reuse=True)
            self.assertEqual(worker.call_count, 2)
            (root / "dirty").touch()
            with self.assertRaises(ws.Failure):
                ws.local_main()

    @unittest.skipUnless(shutil.which("task"), "Нужен Task")
    def test_task_routes(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            shutil.copytree(ws.ROOT / ".tasks", root / ".tasks")
            shutil.copy(ws.ROOT / "Taskfile.yml", root)
            (root / "hack/scripts").mkdir(parents=True)
            (root / "hack/scripts/python-cli.sh").write_text('echo "$1 $2"\n')
            for name, command in (("agent:checkout:verify", "checkout"), ("agent:issue:select", "select"),
                                  ("agent:attempt:status", "attempt"), ("agent:issue:implement", "run"),
                                  ("workspace:automation:setup", "monitor"), ("workspace:automation:start", "start"),
                                  ("workspace:automation:stop", "stop"), ("workspace:automation:status", "status")):
                out = subprocess.check_output(["task", name], cwd=root, text=True,
                                              env={"PATH": os.environ["PATH"], "HOME": d},
                                              stderr=subprocess.DEVNULL)
                self.assertEqual(out.strip(), "workspace.py " + command)

    def test_tick_refreshes_audit_in_existing_automation(self):
        with patch.object(ws, "local_main", return_value="abc"), \
                patch.object(ws, "binding", return_value=({}, {})), \
                patch.object(ws.gh, "ensure_audit_refresh") as refresh, \
                patch.object(ws, "tick_queues", return_value={"status": "empty"}) as queues, \
                patch.object(os, "umask"), patch.object(sys, "stderr", io.StringIO()):
            self.assertEqual(ws.main("tick"), {"status": "empty"})
        refresh.assert_called_once_with({}, {})
        queues.assert_called_once_with({}, {}, "abc")
