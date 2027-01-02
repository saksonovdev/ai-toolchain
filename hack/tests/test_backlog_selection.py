import contextlib
import io
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "scripts"), *sys.path]):
    import agent_workflows as flow
    import backlog
    import backlog_selection as plan
    from local_config import Failure


class Selection(unittest.TestCase):
    def setUp(self):
        self.api = Mock(repo="example/work", repo_id=10)
        self.issues = {n: dict(number=n, id=n * 10, labels=[], state="open") for n in range(1, 13)}
        self.branch = dict(name="backlog", commit=dict(sha="a" * 40))
        self.api.get.side_effect = self.get
        self.meta = {1: dict(priority="high"), 2: dict(labels=["P3"]),
                     3: dict(labels=["P0", "P1"]), 4: dict(labels=["P1"], ordinal=9),
                     5: dict(labels=["P1"], ordinal=1), 6: dict(labels=["P1"], ordinal=1),
                     7: dict(labels=["P0"], dependencies=["TASK-8"]),
                     8: dict(labels=["P3"]), 9: dict(labels=["P0"], dependencies=["TASK-10"]),
                     10: {}, 11: dict(labels=["P0"]), 12: dict(labels=["P0"])}
        self.api.pages.side_effect = lambda _: [i for i in self.issues.values() if i["state"] == "open"]
        self.files = self.board()

    def board(self):
        records = {str(n): dict(title="P0", id=n * 10, state="open", specs=[],
                                url=f"https://github.com/example/work/issues/{n}") for n in self.meta}
        files = backlog.plan({backlog.CONFIG: backlog.SETTINGS}, {}, {}, records)
        for key, (path, meta, body) in backlog.cards(files, records).items():
            files[path] = backlog.render({**meta, **self.meta[int(key)]}, body)
        del files["backlog/tasks/task-10 - GitHub.md"]
        return files

    def get(self, path):
        if path == "/repos/example/work":
            return dict(id=10, full_name=self.api.repo, private=False)
        if path == "/repos/example/work/branches/backlog":
            return self.branch
        return self.issues[int(path.split("/")[-1])]

    def view(self, api, data, *, allow_closed=False):
        self.assertFalse(allow_closed)
        n = data["issue"]
        return dict(issue=self.issues[n], repo_id=10, snapshot="b" * 64, linked=[],
                    admission=dict(fresh=n != 11, paused=n == 12))

    def select(self, lane=flow.PRIMARY, enabled=True):
        self.stderr = io.StringIO()
        with patch.object(flow, "BACKLOG_ACCEPTED", enabled), patch.object(flow, "read_state", return_value=(None, None)), \
                patch.object(flow.gh_issues, "inspect_issue", self.view), \
                patch.object(plan, "fetch", return_value=self.files) as fetch, contextlib.redirect_stderr(self.stderr):
            result = flow.select(self.api, lane)[0]
            if not enabled:
                fetch.assert_not_called()
            return result["issue"] if result else None

    def test_both_lanes(self):
        self.assertFalse(flow.BACKLOG_ACCEPTED)
        self.assertEqual(self.select(enabled=False), 1)
        for lane in (flow.PRIMARY, flow.MAINTENANCE):
            for issue in self.issues.values():
                issue.update(labels=[dict(name="agent:maintenance")] if lane == flow.MAINTENANCE else [])
            self.issues[8]["state"] = "open"
            self.assertEqual(self.select(lane), 5)
            for n in (3, 7, 9, 10):
                self.assertIn(f"#{n}:", self.stderr.getvalue())
            self.issues[8]["state"] = "closed"
            self.assertEqual(self.select(lane), 7)
            self.assertIsNone(self.select(flow.other(lane)))

    def test_classification_labels_do_not_change_selection_in_both_lanes(self):
        for lane in (flow.PRIMARY, flow.MAINTENANCE):
            for issue in self.issues.values():
                issue["labels"] = [dict(name="agent:maintenance")] if lane == flow.MAINTENANCE else []
            self.issues[8]["state"] = "open"
            baseline = self.select(lane)
            for issue in self.issues.values():
                issue["labels"].extend([
                    dict(name="bug"), dict(name="area:github"),
                    dict(name="priority:P0"), dict(name="status:blocked"),
                    dict(name="foreign-label"),
                ])
            self.assertEqual(self.select(lane), baseline)
            self.issues[8]["state"] = "open"

    def test_defaults_and_order(self):
        with patch.object(plan, "fetch", return_value=self.files):
            self.assertEqual(plan.candidates(self.api, [6, 5, 4, 2, 1])[-1], [5, 6, 4, 1, 2])
        self.assertEqual(plan.rank(dict(priority="high", labels=["other"])), ("P2", float("inf")))
        self.assertEqual(plan.rank(dict(labels=["P0", "P0"], ordinal=0)), ("P0", 0))

    def test_chain_and_cycle(self):
        self.issues[8]["state"] = "closed"
        for dep in ("TASK-7", "TASK-10", "TASK-2"):
            self.meta[8]["dependencies"] = [dep]
            self.files = self.board()
            self.assertEqual(self.select(), 5)

    def test_duplicate_keys_block_both_lanes(self):
        path = "backlog/tasks/task-7 - GitHub.md"
        original = self.files[path]
        for field in ('dependencies: []', '"dependencies": []', 'labels: []', '<<: {dependencies: []}'):
            self.files[path] = original.replace('dependencies: ["TASK-8"]',
                                                'dependencies: ["TASK-8"]\n' + field)
            for lane in (flow.PRIMARY, flow.MAINTENANCE):
                for issue in self.issues.values():
                    issue["labels"] = [dict(name="agent:maintenance")] if lane == flow.MAINTENANCE else []
                with self.subTest(field=field, lane=lane), self.assertRaises(Failure):
                    self.select(lane)

    def test_invalid_or_changed_snapshot(self):
        self.issues[5]["id"] = 999
        with self.assertRaises(Failure):
            self.select()
        self.issues[5]["id"] = 50
        with patch.object(plan, "tip", side_effect=["a" * 40, "b" * 40]), self.assertRaises(Failure):
            self.select()
        for files in ({}, {**self.files, backlog.INDEX: "{"}, {**self.files, backlog.CONFIG: ""}):
            self.files = files
            with self.assertRaises(Failure):
                self.select()

    def test_pending_bypasses_board(self):
        pending = dict(status="pending", issue=7)
        with patch.object(flow, "BACKLOG_ACCEPTED", True), patch.object(flow, "dispatch"), \
                patch.object(flow, "read_state", return_value=(pending, None)), patch.object(plan, "snapshot") as read:
            self.assertEqual(flow.handle(self.api, "select-issue", {}), pending)
            read.assert_not_called()

    def test_fetch_pinned_commit_without_checkout(self):
        with tempfile.TemporaryDirectory() as tmp:
            def git(*args):
                return subprocess.check_output(["git", "-C", tmp, *args], text=True).strip()

            git("init", "-q", "--template=", "-b", "backlog")
            for name, value in self.files.items():
                path = Path(tmp, name)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(value)
            git("add", "backlog")
            git("-c", "user.name=Test", "-c", "user.email=test@example.org", "commit", "-qm", "board")
            original = plan.git

            def local(*args):
                return original(*(tmp if arg == "https://github.com/example/work.git" else arg for arg in args))

            with patch.object(plan, "git", local):
                self.assertEqual(plan.fetch(self.api.repo, git("rev-parse", "HEAD")), self.files)
                with self.assertRaises(Failure):
                    plan.fetch(self.api.repo, "a" * 40)
