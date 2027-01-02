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
                for key, value in payload.items():
                    if key == "labels":
                        self.issue["labels"] = [{"name": name} for name in value]
                    elif key == "milestone":
                        if value is None:
                            self.issue["milestone"] = None
                        else:
                            found = [item for item in self.resources[ROOT + "/milestones?state=open"]
                                     if item["number"] == value]
                            if not found:
                                raise AssertionError(value)
                            self.issue["milestone"] = {
                                "number": found[0]["number"], "title": found[0]["title"],
                            }
                    else:
                        self.issue[key] = value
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

    def classification(self, **extra):
        return self.manage(dict(issue=7, operation="plan-classification", **extra))

    def test_catalog_matches_owner_plan(self):
        self.assertIn("agent:maintenance", management.CATALOG)
        self.assertIn("bug", management.LABELS)
        self.assertTrue(set(management.STATUS_LABELS) <= management.CATALOG)
        self.assertTrue(set(management.STATUS_LABELS).isdisjoint(management.LABELS))
        self.assertEqual(tuple(management.RELEASE_STAGES), ("v0.1.0", "v0.2.0"))
        for group, members in management.GROUPS.items():
            self.assertTrue(members, group)
            self.assertTrue(set(members) <= management.MANAGED_LABELS)
        self.assertEqual(set(management.COLORS), set(management.CATALOG) - {
            "bug", "documentation", "enhancement", "agent:maintenance",
        })
        self.assertEqual(management.COLORS["area:github"], "0969DA")
        self.assertEqual(management.COLORS["priority:P0"], "B60205")

    def test_plan_is_read_only_and_shows_changes(self):
        self.api.label(gh.READY, 1)
        self.api.label("area:handbook", 2)
        before = gh.run(self.api, "issue", {"issue": 7, "allow_closed": True})
        plan = self.classification(labels=["bug", "area:github", "priority:P2"], milestone="v0.1.0")
        self.assertFalse(self.api.writes)
        self.assertFalse((Path(".local/config/github-issue-10-7")).exists())
        self.assertEqual(plan["issue"], 7)
        self.assertEqual(plan["status"], "planned")
        self.assertEqual(plan["snapshot"], before["snapshot"])
        self.assertEqual(plan["labels"]["add"], ["area:github", "bug", "priority:P2"])
        self.assertEqual(plan["labels"]["remove"], ["area:handbook"])
        self.assertEqual(plan["milestone"], {
            "current": None, "desired": "v0.1.0", "number": 1, "changed": True,
        })
        self.assertEqual(plan["preserved"], ["agent:ready"])
        self.assertTrue(plan["no_changes"] is False)
        self.assertFalse(plan["paused"])
        self.assertFalse(plan["active"])

    def test_apply_classification_preserves_foreign_labels_and_is_idempotent(self):
        self.api.label(gh.READY, 1)
        self.api.label("status:blocked", 2)
        self.api.label("foreign-label", 3)
        self.api.label("area:handbook", 4)
        before = gh.run(self.api, "issue", {"issue": 7, "allow_closed": True})
        data = self.data("classify", labels=["bug", "area:github", "priority:P2"], milestone="v0.1.0")
        result = self.manage(data)
        self.assertEqual(result["status"], "observed")
        self.assertTrue(result["changed"])
        self.assertEqual(result["labels"], {"add": ["area:github", "bug", "priority:P2"],
                                            "remove": ["area:handbook"]})
        self.assertEqual(result["milestone"], {"current": None, "desired": "v0.1.0"})
        self.assertEqual(len(self.api.writes), 1)
        method, path, payload, expected = self.api.writes[0]
        self.assertEqual((method, path, expected), ("PATCH", ISSUE, 200))
        self.assertEqual(payload["milestone"], 1)
        self.assertEqual(set(payload["labels"]), {
            "agent:ready", "status:blocked", "foreign-label",
            "bug", "area:github", "priority:P2",
        })
        after = gh.run(self.api, "issue", {"issue": 7, "allow_closed": True})
        self.assertEqual(after["admission"], before["admission"])
        self.assertEqual(after["issue"].get("assignees"), before["issue"].get("assignees"))
        self.assertEqual(management.flow.route(after["issue"]),
                         management.flow.route(before["issue"]))
        self.assertEqual(management.flow.may_have_approval(after["issue"]),
                         management.flow.may_have_approval(before["issue"]))
        self.assertEqual([l["name"] for l in after["issue"]["labels"]].count("bug"), 1)
        repeat = self.manage(self.data("classify", labels=["bug", "area:github", "priority:P2"],
                                       milestone="v0.1.0"))
        self.assertEqual(repeat["status"], "observed")
        self.assertFalse(repeat["changed"])
        self.assertEqual(len(self.api.writes), 1)
        plan = self.classification(labels=["bug", "area:github", "priority:P2"], milestone="v0.1.0")
        self.assertTrue(plan["no_changes"])
        self.assertEqual(plan["blockers"], [])
        self.assertEqual(plan["preserved"], ["agent:ready", "foreign-label", "status:blocked"])

    def test_plan_and_apply_reject_conflicts_unknown_and_forbidden_labels(self):
        cases = (
            (dict(labels=["status:blocked"]), "unknown-label"),
            (dict(labels=["agent:maintenance"]), "unknown-label"),
            (dict(labels=["bug", "enhancement"]), "label-conflict"),
            (dict(labels=["bug", "bug"]), "duplicate-labels"),
            (dict(labels=["bug"], milestone="v0.3.0"), "unknown-stage"),
        )
        for extra, blocker in cases:
            with self.subTest(extra=extra):
                plan = self.classification(**extra)
                self.assertIn(blocker, plan["blockers"])
                self.assertFalse(self.api.writes)
                self.assertRaises(Failure, self.manage,
                                  self.data("classify", **extra))
        del self.api.resources[ROOT + "/milestones?state=open"][1]
        plan = self.classification(labels=["documentation"], milestone="v0.2.0")
        self.assertIn("unavailable-stage", plan["blockers"])
        self.assertRaises(Failure, self.manage,
                          self.data("classify", labels=["documentation"], milestone="v0.2.0"))
        self.api.label("bug", 1)
        self.api.label("enhancement", 2)
        plan = self.classification(labels=["bug"])
        self.assertEqual(plan["conflicts"]["current"], ["type: bug, enhancement"])
        self.assertIn("label-conflict", plan["blockers"])
        self.assertRaises(Failure, self.manage,
                          self.data("classify", labels=["bug"]))
        self.assertFalse(self.api.writes)

    def test_pause_and_active_dispatch_block_plan_and_apply(self):
        self.api.label(gh.PAUSED, 1)
        plan = self.classification(labels=["bug"], milestone="v0.1.0")
        self.assertTrue(plan["paused"])
        self.assertIn("paused", plan["blockers"])
        self.assertRaises(Failure, self.manage,
                          self.data("classify", labels=["bug"], milestone="v0.1.0"))
        self.api.label(gh.PAUSED, 2, remove=True)
        self.api.rocket(3)
        for index in (0, 1):
            states = [None, None]
            states[index] = {"issue": 7}
            with patch.object(management.flow, "read_state",
                              side_effect=[(s, None) for s in states]):
                plan = self.classification(labels=["bug"], milestone="v0.1.0")
                self.assertTrue(plan["active"])
                self.assertIn("active", plan["blockers"])
            with patch.object(management.flow, "read_state",
                              side_effect=[(s, None) for s in states]):
                self.assertRaises(Failure, self.manage,
                                  self.data("classify", labels=["bug"], milestone="v0.1.0"))
        self.assertFalse(self.api.writes)

    def test_classification_snapshot_permissions_closed_and_lost_response(self):
        labels = ["bug", "area:github", "priority:P2"]
        data = self.data("classify", labels=labels, milestone="v0.1.0")
        self.api.issue["body"] = "Новое описание"
        self.assertRaises(Failure, self.manage, data)
        self.assertFalse(self.api.writes)
        self.api.issue["body"] = None
        data = self.data("classify", labels=labels, milestone="v0.1.0")
        self.api.resources[ROOT + "/collaborators/example/permission"]["permission"] = "read"
        self.assertRaises(Failure, self.manage, data)
        self.api.resources[ROOT + "/collaborators/example/permission"]["permission"] = "admin"
        self.assertFalse(self.api.writes)

        self.api.issue["state"] = "closed"
        self.api.links.update(totalCount=1, nodes=[
            {"number": 8, "state": "MERGED", "repository": {"databaseId": 10}},
        ])
        plan = self.classification(labels=labels, milestone="v0.1.0")
        self.assertIn("closed", plan["blockers"])
        self.assertRaises(Failure, self.manage,
                          self.data("classify", labels=labels, milestone="v0.1.0"))
        self.api.issue["state"] = "open"
        self.api.links["nodes"] = []
        self.api.links["totalCount"] = 0
        self.assertFalse(self.api.writes)

        self.api.lose_response = True
        labels = ["bug", "area:github", "priority:P2"]
        data = self.data("classify", labels=labels, milestone="v0.1.0")
        result = self.manage(data)
        self.assertEqual(result["status"], "observed")
        self.assertTrue(result["changed"])
        self.assertEqual(self.manage(data), result)
        self.assertEqual(len(self.api.writes), 1)

    def test_classification_lost_response_requires_read_only_reconciliation(self):
        self.api.ignore = self.api.lose_response = True
        labels = ["bug", "area:github", "priority:P2"]
        data = self.data("classify", labels=labels, milestone="v0.1.0")
        self.assertRaises(Failure, self.manage, data)
        self.assertEqual(len(self.api.writes), 1)
        other = self.data("classify", labels=["documentation", "area:github", "priority:P2"], milestone="v0.1.0")
        self.assertRaises(Failure, self.manage, other)
        self.assertEqual(len(self.api.writes), 1)
        self.api.issue["labels"] = [{"name": name} for name in labels]
        self.api.issue["milestone"] = {"number": 1, "title": "v0.1.0"}
        recovered = self.manage(data)
        self.assertEqual(recovered["status"], "observed")
        self.assertTrue(recovered["changed"])
        self.assertEqual(len(self.api.writes), 1)

    def test_accepted_board_priority_is_reflected_and_overrides_explicit_label(self):
        self.api.label("priority:P3", 1)
        cards = {7: (70, {"labels": ["P1"]})}
        with patch.object(management.flow, "BACKLOG_ACCEPTED", True), \
                patch.object(management.backlog_selection, "snapshot",
                             return_value=("a" * 40, cards)) as read:
            plan = self.classification(labels=["bug", "area:github", "priority:P3"],
                                       milestone="v0.1.0")
            self.assertEqual(plan["status"], "planned")
            self.assertEqual(plan["classification"]["priority"], "priority:P1")
            self.assertEqual(plan["classification"]["priority_source"], "board")
            self.assertEqual(plan["priority"]["source"], "board")
            self.assertTrue(plan["priority"]["card"])
            self.assertEqual(plan["desired"]["labels"],
                             ["area:github", "bug", "priority:P1"])
            self.assertIn("priority:P1", plan["labels"]["add"])
            result = self.manage(self.data("classify", labels=["bug", "area:github", "priority:P3"],
                                           milestone="v0.1.0"))
            self.assertEqual(result["status"], "observed")
            names = [item["name"] if isinstance(item, dict) else item
                     for item in self.api.issue["labels"]]
            self.assertIn("priority:P1", names)
            self.assertNotIn("priority:P3", names)
            read.assert_called()

    def test_accepted_board_default_priority_is_p2_and_conflicts_block(self):
        with patch.object(management.flow, "BACKLOG_ACCEPTED", True), \
                patch.object(management.backlog_selection, "snapshot",
                             return_value=("a" * 40, {7: (70, {"labels": []})})):
            plan = self.classification(labels=["bug", "area:github"], milestone="v0.1.0")
            self.assertEqual(plan["classification"]["priority"], "priority:P2")
            self.assertEqual(plan["classification"]["priority_source"], "board")
            result = self.manage(self.data("classify", labels=["bug", "area:github"],
                                           milestone="v0.1.0"))
            self.assertEqual(result["status"], "observed")
            self.assertTrue(result["changed"])
        before = len(self.api.writes)
        for meta in ({"labels": ["P0", "P1"]}, {"labels": "bad"}, {"labels": [], "ordinal": "x"}):
            with patch.object(management.flow, "BACKLOG_ACCEPTED", True), \
                    patch.object(management.backlog_selection, "snapshot",
                                 return_value=("a" * 40, {7: (70, meta)})):
                plan = self.classification(labels=["bug", "area:github"], milestone="v0.1.0")
                self.assertIn("priority-conflict" if isinstance(meta["labels"], list)
                              and len(meta["labels"]) > 1 else "board-error",
                              plan["blockers"])
                self.assertRaises(Failure, self.manage,
                                  self.data("classify", labels=["bug", "area:github"],
                                            milestone="v0.1.0"))
        self.assertEqual(len(self.api.writes), before)

    def test_board_snapshot_error_and_missing_priority_block(self):
        with patch.object(management.flow, "BACKLOG_ACCEPTED", True), \
                patch.object(management.backlog_selection, "snapshot",
                             side_effect=Failure("снимок")):
            plan = self.classification(labels=["bug", "area:github", "priority:P2"],
                                       milestone="v0.1.0")
            self.assertIn("board-error", plan["blockers"])
            self.assertRaises(Failure, self.manage,
                              self.data("classify", labels=["bug", "area:github", "priority:P2"],
                                        milestone="v0.1.0"))
        with patch.object(management.flow, "BACKLOG_ACCEPTED", False), \
                patch.object(management.backlog_selection, "snapshot") as read:
            plan = self.classification(labels=["bug", "area:github"], milestone="v0.1.0")
            self.assertIn("missing-priority", plan["blockers"])
            self.assertEqual(plan["priority"]["source"], "missing")
            self.assertRaises(Failure, self.manage,
                              self.data("classify", labels=["bug", "area:github"],
                                        milestone="v0.1.0"))
            read.assert_not_called()
        self.assertFalse(self.api.writes)

    def test_existing_labels_operations_reject_forbidden_catalog_groups(self):
        for label in ("status:blocked", "status:review", "agent:ready", "agent:paused"):
            with self.subTest(label=label):
                self.assertRaises(Failure, self.manage,
                                  self.data("add-label", label=label))
        self.assertFalse(self.api.writes)
