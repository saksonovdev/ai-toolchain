"""Настройка в чистом Git без доступа к GitHub, OpenCode и Keychain."""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import workspace as ws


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
        self.calls.append((method, path))
        if path.startswith("/api/session?"):
            return []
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
        return {}

    def test_timer_checks_github_before_cli(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve()
            env = {"PATH": "/usr/bin:/bin", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}
            subprocess.run(["git", "init", "-q", "-b", "main"], cwd=root, env=env, check=True)
            script = root / "hack/scripts/python-cli.sh"
            script.parent.mkdir(parents=True)
            script.write_text("touch called\n")
            subprocess.run(["git", "add", "."], cwd=root, env=env, check=True)
            subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=t@example.com",
                            "commit", "-qm", "test"], cwd=root, env=env, check=True)
            sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, env=env, text=True).strip()
            for remote, protected, ok in [("0" * 40, True, False), (sha, False, False), (sha, True, True)]:
                stub = f"""import io, urllib.request
response = io.BytesIO(b'{{"name":"main","protected":{str(protected).lower()},"commit":{{"sha":"{remote}"}}}}')
def fake(url, timeout):
    response.url = url
    return response
urllib.request.urlopen = fake
"""
                with patch.object(ws, "ROOT", root), patch.object(ws, "BRANCH_CHECK", stub + ws.BRANCH_CHECK):
                    command = ws.action()["command"]
                result = subprocess.run(["/bin/sh", "-c", command], env=env, capture_output=True)
                self.assertEqual(result.returncode == 0, ok, result.stderr)
                self.assertEqual((root / "called").exists(), ok)

    def test_setup_twice_and_conflict(self):
        for _ in range(2):
            ws.sessions(self.state, Mock())
            ws.timer(self.state, create=True)
        self.assertEqual(len(self.entries), 1)
        self.assertEqual(len(self.roles), 3)
        self.assertFalse(self.state["enabled"])
        self.entries.append(self.entries[0])
        with self.assertRaises(ws.Failure):
            ws.timer(self.state, create=True)

    def test_legacy_action_migration(self):
        ws.sessions(self.state, Mock())
        item = ws.timer(self.state, create=True)
        item["action"] = ws.action(legacy=True)
        with patch.object(sys, "stderr") as warnings:
            ws.timer(self.state)
            self.assertTrue(warnings.write.called)
        item["action"]["command"] += " "
        with self.assertRaises(ws.Failure):
            ws.timer(self.state)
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
        self.assertEqual(ws.tick(api, self.state, "abc"), "monitor")
        self.state["enabled"] = True
        pending.return_value = {"status": "pending"}
        self.assertEqual(ws.tick(api, self.state, "abc"), "pending")
        select.assert_not_called()
        pending.return_value = None
        self.assertEqual(ws.tick(api, self.state, "abc"), "scheduled")
        self.assertEqual(len([p for m, p in self.calls if p.endswith("/prompt")]), 3)
        queue.return_value = []
        self.assertEqual(ws.tick(api, self.state, "abc"), "empty")
        api.pages.return_value = [dict(tag_name="v0.1.0", draft=False, prerelease=False, published_at="now")]
        self.assertEqual(ws.tick(api, self.state, "abc"), "finished")
        self.assertFalse(self.state["enabled"])

    @unittest.skipUnless(sys.platform == "darwin", "Хранилище использует ACL macOS")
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
