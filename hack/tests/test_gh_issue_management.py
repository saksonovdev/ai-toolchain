import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
with patch.object(sys, "path", [str(HERE.parent / "scripts"), str(HERE), *sys.path]):
    import gh_issue_management as management
    import gh_issues as gh
    import local_config
    from local_config import Failure, Store
    from test_gh_issues import BOT, Fixture, ISSUE, OWNER, ROOT, PR


class API(Fixture):
    lose_response = False
    ignore = False

    def send(self, method, path, payload, expected=200):
        if path == "/graphql":
            return super().send(method, path, payload, expected)
        self.writes.append((method, path, payload, expected))
        if not self.ignore:
            if method == "PATCH" and path == ISSUE:
                self.issue.update(payload)
            elif method == "POST" and path == ISSUE + "/comments" and expected == 201:
                self.resources[path].append(dict(payload, id=99, user=BOT))
                self.issue["comments"] += 1
            elif method == "POST" and path == ISSUE + "/labels":
                self.label(payload["labels"][0], 1, BOT)
            elif method == "DELETE" and path == ISSUE + "/labels/agent%3Amaintenance":
                self.label("agent:maintenance", 2, BOT, remove=True)
            else:
                raise AssertionError(path)
        if self.lose_response:
            raise Failure("timeout")


class ManagementTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(tmp.name)
        Path(".git").mkdir()
        for obj, attr in ((local_config, "require_checkout"), (management.flow, "clean_main")):
            mock = patch.object(obj, attr)
            mock.start()
            self.addCleanup(mock.stop)
        self.api = API()
        self.store = Store("github-issue-10-7")

    def data(self, operation, **extra):
        view = gh.run(self.api, "issue", {"issue": 7, "allow_closed": True})
        return dict(issue=7, source="chat", cleared=True, snapshot=view["snapshot"],
                    request_id=f"{len(self.api.writes):032x}", operation=operation, **extra)

    def manage(self, data):
        return gh.run(self.api, "manage-issue", data)

    def test_round_trip(self):
        self.assertIn("manage-issue", management.flow.gh_runtime.WORKFLOW)
        self.manage(self.data("edit", title="Исправить проверку", body="Описание"))
        self.assertEqual(self.api.issue["body"], "Описание")
        self.manage(self.data("add-label", label="agent:maintenance"))
        self.manage(self.data("remove-label", label="agent:maintenance"))
        self.manage(self.data("close", reason="not_planned"))
        self.assertEqual(self.api.issue["state_reason"], "not_planned")
        data = self.data("reopen")
        with self.assertRaises(Failure):
            gh.verified(self.api, dict(data, allow_closed=True))
        self.manage(data)
        self.assertEqual(self.api.issue["state"], "open")
        rows = self.store.snapshot()[0]
        self.assertEqual(len(rows), 5)
        self.assertTrue(all(r["result"]["status"] == "observed" for r in rows.values()))
        self.assertNotIn("Описание", str(rows))

    def test_closed_issue_only_reopens(self):
        self.api.issue["state"] = "closed"
        self.api.links.update(totalCount=1, nodes=[
            {"number": 8, "state": "MERGED", "repository": {"databaseId": 10}},
        ])
        for operation, extra in (
            ("edit", {"title": "Правка"}),
            ("comment", {"body": "Ответ"}),
            ("add-label", {"label": "bug"}),
            ("close", {"reason": "completed"}),
        ):
            with self.subTest(operation=operation):
                with self.assertRaises(Failure):
                    self.manage(self.data(operation, **extra))
        self.assertFalse(self.api.writes)
        self.manage(self.data("reopen"))
        self.assertEqual(self.api.issue["state"], "open")

    def test_lost_response_and_replay(self):
        self.api.lose_response = True
        data = self.data("comment", body="Подтверждено")
        first = self.manage(data)
        self.assertEqual(first["comment_id"], 99)
        self.assertEqual(self.manage(data), first)
        self.assertRaises(Failure, self.manage, dict(data, body="Другой текст"))
        self.assertEqual(len(self.api.writes), 1)

    def test_unknown_then_read_only(self):
        self.api.ignore = self.api.lose_response = True
        data = self.data("comment", body="Ответ")
        self.assertRaises(Failure, self.manage, data)
        self.assertRaises(Failure, self.manage, self.data("edit", title="Новое"))
        comment = dict(self.api.writes[0][2], id=101, user=OWNER)
        self.api.resources[ISSUE + "/comments"].append(comment)
        self.api.issue["comments"] = 1
        self.assertRaises(Failure, self.manage, data)
        comment["user"] = BOT
        self.assertEqual(self.manage(data)["comment_id"], 101)
        self.assertEqual(len(self.api.writes), 1)

    def test_forbidden(self):
        data = self.data("edit", title="Правка")
        for bad in (dict(data, source="queue"), dict(data, cleared=1), dict(data, labels=[]),
                    self.data("close", reason="duplicate"), self.data("comment", body="/ai-tool hotfix test"),
                    self.data("add-label", label="Agent:Ready"), self.data("remove-label", label=gh.PAUSED),
                    self.data("add-label", label=gh.READY)):
            self.assertRaises(Failure, self.manage, bad)
        self.api.label(gh.PAUSED, 1)
        self.assertRaises(Failure, self.manage, self.data("edit", title="Правка"))
        self.assertFalse(self.api.writes)

    def test_changed_permissions_and_pull(self):
        self.api.links.update(totalCount=1, nodes=[dict(number=8, state="OPEN", repository={"databaseId": 10})])
        data = self.data("edit", title="Правка")
        self.api.resources[ROOT + "/collaborators/example/permission"]["permission"] = "read"
        self.assertRaises(Failure, self.manage, data)
        data = self.data("edit", title="Правка")
        self.api.resources[PR + "/reviews"][0]["body"] = "Стоп"
        self.assertRaises(Failure, self.manage, data)
        self.assertFalse(self.api.writes)

    def test_active_in_either_queue(self):
        for index in (0, 1):
            states = [None, None]
            states[index] = {"issue": 7}
            with patch.object(management.flow, "read_state", side_effect=[(s, None) for s in states]):
                self.assertRaises(Failure, self.manage, self.data("edit", title="Замена цели"))
        self.assertFalse(self.api.writes)
