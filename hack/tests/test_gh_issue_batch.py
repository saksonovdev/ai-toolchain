import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch, Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import gh_issue_batch as batch


def view(n=1, rocket=False, paused=False):
    return dict(issue=dict(number=n, id=100+n, title="Example", updated_at="time"),
                snapshot=str(n)*64, owner_id=42, linked=[],
                admission=dict(paused=paused, pause_at=None, signals={"agent:ready": "time"},
                               fresh=["agent:ready"]),
                reactions=[dict(content="rocket", id=33, user=dict(id=42 if rocket else 43,
                                                                   type="User"))])


class BatchTest(unittest.TestCase):
    def setUp(self):
        self.api = Mock(repo="example/book", repo_id=10, owner_id=42)
        p = patch.object(batch, "inspect_issue")
        self.inspect = p.start()
        self.addCleanup(p.stop)

    def call(self, cmd="approve", ids=(1,), confirm=True):
        data = dict(ids=ids, confirm=False)
        if confirm:
            with patch.object(batch, "inspect_issue", side_effect=lambda api, d:
                              self.inspect.return_value if self.inspect.side_effect is None
                              else view(d["issue"], rocket=cmd == "revoke")):
                data["planID"] = batch.run(self.api, "issue-"+cmd, data)["planID"]
            data["confirm"] = True
        return batch.run(self.api, "issue-"+cmd, data)

    @patch.object(batch.subprocess, "Popen")
    def test_discussion_changed_since_preview(self, app):
        self.inspect.return_value = view()
        plan = self.call(confirm=False)
        self.inspect.return_value["snapshot"] = "b"*64
        with self.assertRaisesRegex(batch.Failure, "ISSUE_PLAN"):
            batch.run(self.api, "issue-approve", dict(ids=[1], confirm=True, planID=plan["planID"]))
        app.assert_not_called()

    def test_strict_ids(self):
        self.assertEqual(batch.parse("2,1", "preview"), [2, 1])
        for value in ("", "1,1", "01", "0", "1;exit", "1, 2", "1,2,3,4,5,6,7,8,9,10,11"):
            with self.assertRaises(batch.Failure):
                batch.parse(value, "preview")
        with self.assertRaises(batch.Failure):
            batch.parse("1", "yes")

    @patch.object(batch.subprocess, "Popen")
    def test_preview_pause_noop(self, app):
        self.inspect.return_value = view()
        self.assertEqual(self.call(confirm=False)["issues"][0]["action"], "add")
        self.assertEqual(self.call("revoke")["issues"][0]["action"], "unchanged")
        self.inspect.return_value = view(rocket=True)
        self.assertEqual(self.call()["issues"][0]["action"], "unchanged")
        self.inspect.return_value = view(paused=True)
        with self.assertRaises(batch.Failure):
            self.call()
        app.assert_not_called()

    def fake_app(self, directory, body):
        app = Path(directory) / "helper"
        app.write_text(f"#!{sys.executable} -I\nimport json,sys\nplan=json.loads(input())\n" + body)
        app.chmod(0o700)
        return patch.object(batch, "APP", str(app))

    def test_confirm_revoke(self):
        self.inspect.side_effect = [view(rocket=True), view(rocket=True), view()]
        with tempfile.TemporaryDirectory() as d, self.fake_app(d, """
assert plan['issues'][0]['reaction']==33
print('ready 1',flush=True)
assert json.loads(input())=={'snapshot':'1'*64,'number':1}
print('done 1',flush=True)
"""):
            result = self.call("revoke")["issues"][0]
            self.assertEqual(result["action"], "removed")
            self.assertEqual(result["fresh"], ["agent:ready"])

    def test_partial_and_changed_snapshot(self):
        for changed in (True, False):
            self.inspect.side_effect = [view(), view(2), view(), view(rocket=True),
                                        dict(view(2), snapshot="changed") if changed else view(2)]
            with tempfile.TemporaryDirectory() as d, self.fake_app(d, """
print('ready 1',flush=True)
input()
print('done 1',flush=True)
print('ready 2',flush=True)
sys.stdin.readline()
sys.exit(1)
"""):
                with self.assertRaisesRegex(batch.Failure, r"\[1\].*#2"):
                    self.call(ids=(1, 2))
                self.assertEqual(self.inspect.call_count, 5)
                self.inspect.reset_mock()

    def test_cancel_or_expired(self):
        self.inspect.return_value = view()
        with tempfile.TemporaryDirectory() as d, self.fake_app(d, "sys.exit(1)"):
            with self.assertRaises(batch.Failure):
                self.call()
            self.assertEqual(self.inspect.call_count, 1)

    @unittest.skipUnless(sys.platform == "darwin", "Нужен macOS SDK")
    def test_native_validation(self):
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as d:
            binary = Path(d) / "test"
            subprocess.run(["xcrun", "swiftc", "-parse-as-library", "-DTESTING",
                            root / "owner/IssueApproval.swift", root / "tests/ApprovalTest.swift",
                            "-o", binary], check=True)
            self.inspect.return_value = view()
            plan = self.call(confirm=False)
            subprocess.run([binary], input=json.dumps(plan), text=True, check=True)
