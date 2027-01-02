from copy import deepcopy
import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "scripts"), *sys.path]):
    import agent_workflows
    import gh_issue_management
    import gh_issues as gh
    import gh_runtime
    from local_config import Failure


OWNER = {"id": 1, "login": "example", "type": "User"}
OTHER = {"id": 2, "login": "other", "type": "User"}
RESUMER = {"id": 4, "login": "resumer", "type": "User"}
BOT = {"id": 3, "login": "dev[bot]", "type": "Bot"}
ROOT = "/repos/example/work"
ISSUE = ROOT + "/issues/7"
PR = ROOT + "/pulls/8"


def at(second):
    return f"2026-01-01T00:00:{second:02d}Z"


class Fixture:
    repo = "example/work"
    repo_id = 10
    owner_id = 1
    bots = {"develop": {"id": 3, "login": "dev[bot]"}}

    def __init__(self):
        self.approvers = []
        self.issue = {
            "number": 7, "id": 70, "node_id": "I_7", "state": "open", "title": "Issue", "body": None,
            "user": OWNER, "labels": [], "milestone": None,
            "reactions": {"total_count": 0}, "comments": 0,
        }
        self.links = {"nodes": [], "totalCount": 0, "pageInfo": {"hasNextPage": False}}
        self.graph = {"data": {"repository": {
            "databaseId": 10, "issue": {"id": "I_7", "closedByPullRequestsReferences": self.links},
        }}}
        self.resources = {
            ISSUE: self.issue, ISSUE + "/timeline": [], ISSUE + "/comments": [],
            ISSUE + "/reactions": [],
            ROOT + "/milestones?state=open": [
                {"number": 1, "title": "v0.1.0", "state": "open"},
                {"number": 2, "title": "v0.2.0", "state": "open"},
            ],
            ROOT + "/issues?state=open": [
                self.issue, {"pull_request": {}}, {"state": "closed"},
            ],
            ROOT + "/collaborators/example/permission": {"user": OWNER, "permission": "admin"},
            ROOT + "/collaborators/other/permission": {"user": OTHER, "permission": "read"},
            PR: {
                "id": 80, "number": 8, "state": "open", "title": "PR", "user": BOT,
                "body": "Closes #7", "head": {"sha": "a" * 40}, "updated_at": at(1),
                "base": {"repo": {"id": 10}, "sha": "b" * 40}, "comments": 1, "review_comments": 1,
            },
            ROOT + "/issues/8/timeline": [],
            ROOT + "/issues/8/comments": [{"id": 5, "user": OTHER, "body": "Комментарий"}],
            PR + "/reviews": [{"id": 6, "user": OWNER, "body": "Ревью"}],
            PR + "/comments": [{"id": 7, "user": OTHER, "body": "Строка"}],
        }
        self.writes = []

    def get(self, path):
        return deepcopy(self.resources[path])

    pages = get

    def send(self, method, path, payload, expected=200):
        if path == "/graphql" and method == "POST":
            assert payload["variables"] == {"owner": "example", "repo": "work", "number": 7}
            assert "closedByPullRequestsReferences" in payload["query"]
            return deepcopy(self.graph)
        self.writes.append((method, path, payload, expected))
        if path == ISSUE + "/assignees" and not getattr(self, "ignored", False):
            self.issue["assignees"].append(BOT)
        if path.startswith(ISSUE + "/labels"):
            return [{"name": gh.PAUSED}] if method == "POST" else []
        return deepcopy(self.issue)

    def label(self, name, second, user=OWNER, remove=False):
        labels = self.issue["labels"]
        (labels.remove if remove else labels.append)({"name": name})
        self.resources[ISSUE + "/timeline"].append({
            "event": "unlabeled" if remove else "labeled", "actor": user,
            "created_at": at(second), "label": {"name": name},
        })

    def rocket(self, second, user=OWNER):
        self.resources[ISSUE + "/reactions"].append({
            "id": second, "content": "rocket", "created_at": at(second), "user": user,
        })
        self.issue["reactions"]["total_count"] += 1


class IssueTests(unittest.TestCase):
    def setUp(self):
        self.api = Fixture()
        self.resources = self.api.resources

    def view(self, **extra):
        return json.loads(json.dumps(gh.run(self.api, "issue", {"issue": 7, **extra})))

    def request(self, source="queue", **extra):
        return {"issue": 7, "source": source, "snapshot": self.view(**extra)["snapshot"],
                "cleared": True, **extra}

    def test_workspace_base_is_protected_and_separate_from_snapshot(self):
        main = dict(name="main", protected=True, commit=dict(sha="c" * 40))
        self.resources[ROOT + "/branches/main"] = main
        view = self.view(workspace_base=True)
        self.assertEqual(view["workspace_base"], main["commit"]["sha"])
        self.assertEqual(view["snapshot"], self.view()["snapshot"])
        main["protected"] = False
        self.assertRaises(Failure, self.view, workspace_base=True)

    def test_assign_only_after_authorization_and_recheck(self):
        self.api.issue["assignees"] = [OTHER]
        with self.assertRaises(Failure):
            gh.run(self.api, "assign", self.request())
        self.api.rocket(1)
        data = self.request()
        self.assertEqual(gh.run(self.api, "assign", data)["assignee"], BOT["login"])
        self.assertEqual(self.api.issue["assignees"], [OTHER, BOT])
        with self.assertRaises(Failure):
            gh.run(self.api, "assign", data)
        gh.run(self.api, "assign", self.request())
        self.assertEqual(self.api.writes, [("POST", ISSUE + "/assignees", {"assignees": ["dev[bot]"]}, 201)])

    def test_assignment_fallback_requires_confirmed_denial_and_same_snapshot(self):
        self.api.issue["assignees"] = []
        self.resources[ISSUE + "/labels"] = self.api.issue["labels"]
        original = self.api.send
        denial = Failure("unknown")

        def send(method, path, payload, expected=200):
            if path == ISSUE + "/assignees":
                raise denial
            if path == ISSUE + "/labels":
                self.api.issue["labels"].append({"name": payload["labels"][0]})
            return original(method, path, payload, expected)

        self.api.send = send
        with self.assertRaises(Failure):
            gh.run(self.api, "assign", self.request("chat"))
        denial = gh.Forbidden("403")
        data = self.request("chat")
        with patch.object(gh, "authorize", side_effect=Failure("stale")), self.assertRaises(Failure):
            gh.run(self.api, "assign", data)
        self.assertFalse(self.api.writes)
        for _ in range(2):
            self.assertEqual(gh.run(self.api, "assign", self.request("chat")),
                             {"issue": 7, "status": "labeled", "label": "agent:develop"})
        self.assertEqual(self.api.writes, [("POST", ISSUE + "/labels", {"labels": ["agent:develop"]}, 200)])

    def test_ignored_assignment_is_not_success(self):
        self.api.issue["assignees"] = []
        self.api.ignored = True
        with self.assertRaisesRegex(Failure, "не подтвердил"):
            gh.run(self.api, "assign", self.request("chat"))

    def test_review_request_matches_both_tips_in_snapshot(self):
        data = dict(self.request("chat", pr=8), sha="a" * 40, base_sha="b" * 40)
        gh.authorize(self.api, data)
        with self.assertRaises(Failure):
            gh.authorize(self.api, dict(data, base_sha="c" * 40))
        self.resources[PR]["base"]["sha"] = "c" * 40
        with self.assertRaises(Failure):
            gh.authorize(self.api, dict(data, base_sha="c" * 40))

    def test_chat_is_explicit_and_does_not_persist(self):
        self.assertEqual(gh.run(self.api, "queue", {}), [self.api.issue])
        data = self.request("chat")
        self.assertEqual(gh.authorize(self.api, dict(data, branch="ai/test")), self.api.issue)
        for key, bad in (("issue", True), ("pr", None), ("source", "queue"), ("source", "other"),
                         ("snapshot", ""), ("cleared", 1), ("cleared", False)):
            with self.subTest(key=key, bad=bad), self.assertRaises(Failure):
                gh.authorize(self.api, {**data, key: bad})
        for key in data:
            with self.assertRaises(Failure):
                gh.authorize(self.api, {k: v for k, v in data.items() if k != key})

    proposal = dict(action="Добавить", object="тест", subject="отказа при повторе поля",
                    file="hack/tests/test_gh_issues.py", problem="Парсер принимает повтор поля",
                    acceptance="Парсер отклоняет повтор поля",
                    labels=["enhancement", "area:tooling", "priority:P2"],
                    milestone="v0.1.0")

    def preview(self, data):
        raw = json.dumps(data).encode()
        with (patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(raw))),
              patch.object(gh_runtime, "current", side_effect=AssertionError),
              contextlib.redirect_stdout(io.StringIO()) as output):
            gh_runtime.workflow("preview-issue")
        return json.loads(output.getvalue())

    def test_creation_only_from_chat_after_local_steps_are_separated(self):
        for field in ("problem", "subject", "acceptance"):
            for step in ("перезапустите сервис после правки", "перезапусти сервис",
                         "прочитайте отчёт", "нужно очистить кеш", "сверь результат"):
                self.reject_proposal({field: self.proposal[field] + ", " + step})
        mixed = dict(self.proposal, local="Запустить проверку на машине")
        with self.assertRaises(Failure):
            self.preview(mixed)
        with self.assertRaises(Failure):
            gh.run(self.api, "create-issue", dict(mixed, source="chat"))
        del mixed["local"]
        body = self.preview(mixed)
        self.assertEqual(body["title"], "Добавить тест отказа при повторе поля")
        self.assertIn("`hack/tests/test_gh_issues.py`", body["body"])
        self.assertNotIn("Запустить", body["body"])
        self.assertEqual(body["classification"], {
            "type": "enhancement", "area": "area:tooling", "priority": "priority:P2",
            "milestone": "v0.1.0", "priority_source": "proposal",
        })
        self.assertEqual(body["labels"], ["area:tooling", "enhancement", "priority:P2"])
        self.assertEqual(body["milestone"], "v0.1.0")
        with self.assertRaises(Failure):
            gh.run(self.api, "create-issue", dict(mixed, source="queue"))
        with self.assertRaises(Failure):
            gh.run(self.api, "create-issue", dict(mixed, source="chat"))
        with self._checkout() as calls:
            data = dict(mixed, source="chat", request_id="a" * 32)
            created = self._fake_create()
            result = gh.run(self.api, "create-issue", data)
            self.assertEqual(result["number"], 9)
            self.assertEqual(self.api.writes, [(
                "POST", ROOT + "/issues",
                {"title": body["title"], "body": body["body"],
                 "labels": body["labels"], "milestone": 1}, 201)])
            self.assertEqual(gh.run(self.api, "create-issue", data), result)
            self.assertEqual(len(self.api.writes), 1)
            self.resources[ROOT + "/milestones?state=open"] = []
            self.assertEqual(gh.run(self.api, "create-issue", data), result)
            self.assertEqual(len(self.api.writes), 1)
            changed = dict(data, labels=["bug", "area:github", "priority:P1"])
            with self.assertRaises(Failure):
                gh.run(self.api, "create-issue", changed)
            self.assertEqual(len(self.api.writes), 1)
            bad_item = {"number": 10, "id": 100, "state": "open", "title": body["title"],
                        "body": body["body"], "user": BOT,
                        "labels": [{"name": name} for name in body["labels"]],
                        "milestone": None}
            with patch.object(self.api, "pages", return_value=[bad_item]):
                bad = gh.created_issue(
                    self.api, {"title": body["title"], "body": body["body"],
                               "labels": body["labels"]},
                    {"milestone": "v0.1.0"}, bad_item)
            self.assertIsNone(bad)
        self.assertIsNotNone(created)

    def _checkout(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(tmp.name)
        Path(".git").mkdir()
        patches = contextlib.ExitStack()
        self.addCleanup(patches.close)
        patches.enter_context(patch.object(gh, "git", return_value=SimpleNamespace(
            returncode=0, stdout=b"hack/tests/test_gh_issues.py\0")))
        import agent_workflows
        import local_config
        patches.enter_context(patch.object(local_config, "require_checkout"))
        patches.enter_context(patch.object(agent_workflows, "clean_main"))
        patches.enter_context(patch.object(agent_workflows, "check_journals"))
        return patches

    def _fake_create(self, *, lose_before=False):
        calls = {"lose_before": lose_before}

        def send(method, path, payload, expected=200):
            self.api.writes.append((method, path, payload, expected))
            if calls["lose_before"]:
                raise Failure("timeout before create")
            item = {"number": 9, "id": 90, "state": "open", "title": payload["title"],
                    "body": payload["body"], "user": BOT,
                    "labels": [{"name": name} for name in payload["labels"]],
                    "milestone": {"number": payload["milestone"], "title": "v0.1.0"}}
            self.resources[ROOT + "/issues?state=open"].append(item)
            return item

        self.api.send = send
        return calls

    def test_creation_lost_response_is_reconciled_without_duplicate(self):
        data = dict(self.proposal, source="chat", request_id="b" * 32)
        with self._checkout():
            calls = self._fake_create(lose_before=True)
            with self.assertRaises(Failure):
                gh.run(self.api, "create-issue", data)
            self.assertEqual(len(self.api.writes), 1)
            self.resources[ROOT + "/milestones?state=open"] = []
            self.resources[ROOT + "/issues?state=open"].append({
                "number": 9, "id": 90, "state": "open", "title": "Добавить тест отказа при повторе поля",
                "body": data and ("## Проблема\n\nПарсер принимает повтор поля.\n\n"
                                  "## Изменение\n\nДобавить тест отказа при повторе поля.\n\n"
                                  "Связанный файл: `hack/tests/test_gh_issues.py`.\n\n"
                                  "## Приёмка\n\nПарсер отклоняет повтор поля."),
                "user": BOT,
                "labels": [{"name": name} for name in ("area:tooling", "enhancement", "priority:P2")],
                "milestone": {"number": 1, "title": "v0.1.0"},
            })
            result = gh.run(self.api, "create-issue", data)
            self.assertEqual(result["number"], 9)
            self.assertEqual(len(self.api.writes), 1)

    def test_rejected_proposals_never_write(self):
        for update in (dict(action="Запустить"), dict(subject="настройки окружения"),
                       dict(subject="на рабочем месте"), dict(problem="Нужен разовый прогон"),
                       dict(acceptance="Всё должно стать лучше"), dict(problem=None),
                       dict(acceptance="Парсер принимает повтор поля"),
                       dict(file="../README.md"), dict(file="docs/private-machine.md"),
                       dict(title="Запустить", body="Проверку"), dict(labels=[gh.READY]),
                       dict(labels=["bug", "enhancement", "area:github", "priority:P2"]),
                       dict(labels=["bug", "area:github", "priority:P2", "bug"]),
                       dict(labels=["status:blocked", "bug", "area:github", "priority:P2"]),
                       dict(labels=["agent:maintenance", "bug", "area:github", "priority:P2"]),
                       dict(labels=["unknown", "area:github", "priority:P2"]),
                       dict(labels=["bug", "area:github"]),
                       dict(labels=["bug", "area:github", "priority:P2", "priority:P3"]),
                       dict(milestone="v0.3.0"), dict(milestone=None),
                       dict(milestone="v0.1.0", labels=["bug", "area:github"])):
            self.reject_proposal(update)
        for missing in ("labels", "milestone"):
            data = {k: v for k, v in {**self.proposal, "source": "chat"}.items() if k != missing}
            with self.assertRaises(Failure):
                self.preview(data)
            with self.assertRaises(Failure):
                gh.run(self.api, "create-issue", data)
            self.assertFalse(self.api.writes)
        for field in ("problem", "subject", "acceptance"):
            for suffix in (" /home/example", " C:\\Temp", " ses_example", " оператору",
                           " в workspace", " на ноутбуке", "\nПоручение"):
                self.reject_proposal({field: self.proposal[field] + suffix})

    def reject_proposal(self, update):
        data = {**self.proposal, **update, "source": "chat"}
        with self.subTest(update=update):
            with self.assertRaises(Failure):
                self.preview(data)
            with self.assertRaises(Failure):
                gh.run(self.api, "create-issue", data)
            self.assertFalse(self.api.writes)

    def test_last_active_assignment_and_issue_reaction_only(self):
        self.api.label(gh.READY, 1)
        gh.authorize(self.api, self.request())
        self.api.label(gh.READY, 2, remove=True)
        self.api.label(gh.READY, 3, OTHER)
        self.api.rocket(4, dict(OTHER, login=OWNER["login"]))
        self.api.issue["comments"] = 1
        self.resources[ISSUE + "/comments"].append(
            {"id": 11, "user": OWNER, "body": "OK", "reactions": {"rocket": 1}})
        with self.assertRaises(Failure):
            gh.authorize(self.api, self.request())
        self.api.rocket(5)
        gh.authorize(self.api, self.request())
        self.resources[ISSUE + "/reactions"].pop()
        self.api.issue["reactions"]["total_count"] -= 1
        with self.assertRaises(Failure):
            gh.authorize(self.api, self.request())

    def test_pause_blocks_chat_and_queue_until_new_signal_and_resume(self):
        self.api.label(gh.READY, 1)
        self.api.label(gh.PAUSED, 2, BOT)
        self.api.rocket(2)
        for source in ("chat", "queue"):
            with self.assertRaises(Failure):
                gh.run(self.api, "resume", self.request(source))
        self.resources[ISSUE + "/reactions"][0]["created_at"] = at(3)
        data = self.request()
        with self.assertRaises(Failure):
            gh.authorize(self.api, data)
        gh.run(self.api, "resume", data)
        self.assertEqual(self.api.writes, [("DELETE", ISSUE + "/labels/agent%3Apaused", None, 200)])
        self.api.label(gh.PAUSED, 4, BOT, remove=True)
        with self.assertRaises(Failure):
            gh.authorize(self.api, data)
        gh.authorize(self.api, self.request())

    def test_removing_pause_alone_does_not_restore_admission(self):
        self.api.rocket(1)
        self.api.label(gh.PAUSED, 2)
        self.api.label(gh.PAUSED, 3, OTHER, remove=True)
        for source in ("queue", "chat"):
            with self.assertRaises(Failure):
                gh.authorize(self.api, self.request(source))
        self.api.label(gh.READY, 4)
        gh.authorize(self.api, self.request())

    def test_delegated_label_does_not_grant_discussion_trust(self):
        self.api.label(gh.READY, 1, OTHER)
        entry = {"github_id": "2", "permissions": [gh.APPROVE]}
        with self.assertRaises(Failure):
            gh.authorize(self.api, self.request(approvers=[entry]))
        self.api.approvers = [entry]
        self.assertFalse(self.view()["actors"]["2"]["trusted"])
        gh.authorize(self.api, self.request())
        self.api.label(gh.READY, 2, remove=True)
        self.api.label(gh.READY, 3, BOT)
        self.assertFalse(self.view()["admission"]["fresh"])

    def test_policy_change_invalidates_snapshot_even_without_signal_change(self):
        self.api.rocket(1)
        self.api.approvers = [{"github_id": "2", "permissions": [gh.RESUME, gh.APPROVE]},
                              {"github_id": "4", "permissions": [gh.RESUME]}]
        data = self.request()
        self.api.approvers[0]["permissions"].reverse()
        self.api.approvers.reverse()
        gh.authorize(self.api, data)
        self.api.approvers[1]["permissions"].pop()
        with self.assertRaises(Failure):
            gh.authorize(self.api, data)
        self.api.approvers.clear()
        with self.assertRaises(Failure):
            gh.authorize(self.api, data)
        gh.authorize(self.api, self.request())

    def test_split_rockets_and_latest_pause(self):
        self.api.approvers = [{"github_id": "2", "permissions": [gh.APPROVE]},
                              {"github_id": "4", "permissions": [gh.RESUME]}]
        self.api.label(gh.PAUSED, 1, BOT)
        self.api.rocket(2, RESUMER)
        self.assertFalse(self.view()["admission"]["fresh"])
        with self.assertRaises(Failure):
            gh.run(self.api, "resume", self.request())
        gh.run(self.api, "resume", self.request("chat"))
        self.api.label(gh.PAUSED, 3, BOT, remove=True)
        gh.authorize(self.api, self.request("chat"))
        self.api.rocket(4, OTHER)
        gh.authorize(self.api, self.request())
        self.api.label(gh.PAUSED, 5, BOT)
        with self.assertRaises(Failure):
            gh.run(self.api, "resume", self.request("chat"))
        self.api.label(gh.PAUSED, 6, OTHER, remove=True)
        reactions = self.resources[ISSUE + "/reactions"]
        for resume, approve in ((5, 7), (7, 5)):
            reactions[0]["created_at"] = at(resume)
            reactions[1]["created_at"] = at(approve)
            self.assertFalse(self.view()["admission"]["fresh"])
            with self.assertRaises(Failure):
                gh.authorize(self.api, self.request())
            if resume == 5:
                with self.assertRaises(Failure):
                    gh.authorize(self.api, self.request("chat"))
        reactions[1]["created_at"] = at(8)
        gh.authorize(self.api, self.request())
        reactions.pop(0)
        self.api.issue["reactions"]["total_count"] -= 1
        self.assertFalse(self.view()["admission"]["fresh"])

    def test_resume_queue_with_label_and_rocket(self):
        self.api.approvers = [{"github_id": "2", "permissions": [gh.APPROVE]},
                              {"github_id": "4", "permissions": [gh.RESUME]}]
        self.api.label(gh.PAUSED, 1, BOT)
        self.api.label(gh.READY, 2, OTHER)
        for source in ("queue", "chat"):
            with self.assertRaises(Failure):
                gh.run(self.api, "resume", self.request(source))
        self.api.rocket(3, RESUMER)
        gh.run(self.api, "resume", self.request())

    def test_non_human_and_duplicate_rockets(self):
        self.api.approvers = [{"github_id": "2", "permissions": [gh.APPROVE]}]
        self.api.rocket(1, dict(OTHER, type="Bot"))
        self.api.rocket(2, dict(OWNER, login="some[bot]"))
        self.assertFalse(self.view()["admission"]["fresh"])
        self.api.rocket(3, OTHER)
        self.api.rocket(4, OTHER)
        with self.assertRaises(Failure):
            self.view()

    def test_pause_when_history_unavailable_but_never_on_pr_or_closed_issue(self):
        del self.resources[ISSUE + "/timeline"]
        with self.assertRaises(Failure):
            self.view()
        gh.run(self.api, "pause", {"issue": 7})
        for change in ({"state": "closed"}, {"state": "open", "pull_request": {}}):
            self.api.issue.update(change)
            with self.assertRaises(Failure):
                gh.run(self.api, "pause", {"issue": 7})
        self.assertEqual(self.api.writes, [("POST", ISSUE + "/labels", {"labels": [gh.PAUSED]}, 200)])

    def test_pause_requires_confirmation(self):
        with patch.object(self.api, "send", return_value=[]), self.assertRaises(Failure):
            gh.run(self.api, "pause", {"issue": 7})

    def test_implicit_pr_and_current_permissions(self):
        self.api.links.update(totalCount=1, nodes=[
            {"number": 8, "state": "OPEN", "repository": {"databaseId": 10}},
        ])
        self.assertEqual(self.view()["linked"], [8])
        self.assertFalse(self.view()["actors"]["3"]["trusted"])
        info = self.resources[ROOT + "/collaborators/other/permission"]
        for permission in ("none", "read", "triage", "write", "maintain", "admin"):
            info["permission"] = permission
            self.assertEqual(self.view()["actors"]["2"]["trusted"],
                             permission in ("write", "maintain", "admin"))
        info["user"] = OWNER
        with self.assertRaises(Failure):
            self.view()

    def test_closed_issue_with_merged_or_closed_link_is_read_only(self):
        for state in ("MERGED", "CLOSED"):
            with self.subTest(state=state):
                api = Fixture()
                api.issue["state"] = "closed"
                api.links.update(totalCount=1, nodes=[
                    {"number": 8, "state": state, "repository": {"databaseId": 10}},
                ])
                view = gh.run(api, "issue", {"issue": 7, "allow_closed": True})
                self.assertEqual(view["issue"]["state"], "closed")
                self.assertEqual((view["linked"], view["pulls"]), ([], []))
                with self.assertRaises(Failure):
                    gh.run(api, "issue", {"issue": 7})
                data = {"issue": 7, "source": "queue", "cleared": True,
                        "snapshot": view["snapshot"], "allow_closed": True}
                with self.assertRaises(Failure):
                    gh.authorize(api, data)
                with self.assertRaises(Failure):
                    gh.run(api, "assign", data)
                with self.assertRaises(Failure):
                    gh.run(api, "pause", {"issue": 7})
                self.assertFalse(api.writes)

    def test_mixed_links_keep_only_open_pr_active(self):
        self.api.links.update(totalCount=3, nodes=[
            {"number": 9, "state": "MERGED", "repository": {"databaseId": 10}},
            {"number": 8, "state": "OPEN", "repository": {"databaseId": 10}},
            {"number": 10, "state": "CLOSED", "repository": {"databaseId": 10}},
        ])
        view = self.view()
        self.assertEqual(view["linked"], [8])
        self.assertEqual([pull["pr"]["number"] for pull in view["pulls"]], [8])
        self.api.issue["state"] = "closed"
        view = self.view(allow_closed=True)
        self.assertEqual(view["linked"], [8])
        self.assertEqual([pull["pr"]["number"] for pull in view["pulls"]], [8])

    def test_unknown_or_incomplete_links_fail(self):
        valid = {"number": 8, "state": "OPEN", "repository": {"databaseId": 10}}
        for nodes, total in (
            ([dict(valid, state="UNKNOWN")], 1),
            ([dict(valid, state="open")], 1),
            ([dict(valid, state=None)], 1),
            ([{"number": 8, "repository": {"databaseId": 10}}], 1),
            ([{"state": "OPEN", "repository": {"databaseId": 10}}], 1),
            ([dict(valid, repository={"databaseId": 11})], 1),
            ([valid], 2),
            ([valid, dict(valid, state="MERGED")], 2),
        ):
            with self.subTest(nodes=nodes, total=total):
                api = Fixture()
                api.issue["state"] = "closed"
                api.links.update(totalCount=total, nodes=nodes)
                with self.assertRaises(Failure):
                    gh.run(api, "issue", {"issue": 7, "allow_closed": True})
        api = Fixture()
        api.issue["state"] = "merged"
        with self.assertRaises(Failure):
            gh.run(api, "issue", {"issue": 7, "allow_closed": True})
        api = Fixture()
        api.resources[ISSUE + "/timeline"].append({
            "event": "cross-referenced", "source": {"issue": {
                "pull_request": {}, "repository_url": "https://api.github.com" + ROOT,
                "state": "unknown", "number": 8,
            }},
        })
        with self.assertRaises(Failure):
            gh.run(api, "issue", {"issue": 7, "allow_closed": True})

    def test_changed_discussion_history_permission_or_head_requires_reassessment(self):
        data = self.request("chat")
        self.resources[ISSUE + "/timeline"].append({
            "event": "cross-referenced", "source": {"issue": {
                "pull_request": {}, "repository_url": "https://api.github.com" + ROOT,
                "state": "open", "number": 8,
            }},
        })
        with self.assertRaises(Failure):
            gh.authorize(self.api, data)
        self.assertEqual(self.view()["pulls"][0]["sha"], "a" * 40)
        for obj, key, value in (
            (self.api.issue, "body", "Новая цель"),
            (self.resources[PR], "title", "Правка"),
            (self.resources[PR]["head"], "sha", "b" * 40),
            (self.resources[ROOT + "/issues/8/comments"][0], "body", "Стоп"),
            (self.resources[PR + "/reviews"][0], "body", "Стоп"),
            (self.resources[PR + "/comments"][0], "body", "Стоп"),
            (self.resources[ROOT + "/collaborators/other/permission"], "permission", "write"),
        ):
            data = self.request("chat")
            obj[key] = value
            with self.subTest(key=key), self.assertRaises(Failure):
                gh.authorize(self.api, data)

    def test_explicit_pr_cannot_be_dropped(self):
        data = self.request("chat", pr=8)
        gh.authorize(self.api, data)
        del data["pr"]
        with self.assertRaises(Failure):
            gh.authorize(self.api, data)

    def test_head_change_during_inspection(self):
        get = self.api.get

        def changed(path):
            result = get(path)
            if path == PR:
                self.resources[PR]["head"]["sha"] = "c" * 40
            return result

        with patch.object(self.api, "get", changed), self.assertRaises(Failure):
            self.view(pr=8)

    def test_incomplete_or_ambiguous_evidence(self):
        for obj, key, value in (
            (self.api.graph, "errors", [{"message": "partial"}]),
            (self.api.links["pageInfo"], "hasNextPage", True),
            (self.api.links, "totalCount", 1),
            (self.api.issue, "comments", 1),
            (self.api.issue, "labels", [{"name": gh.READY}]),
            (self.api.issue["reactions"], "total_count", 1),
            (self.resources[PR], "review_comments", 0),
        ):
            with self.subTest(key=key), patch.dict(obj, {key: value}), self.assertRaises(Failure):
                self.view(pr=8)
        self.api.label(gh.READY, 1)
        self.api.label(gh.READY, 1, remove=True)
        with self.assertRaises(Failure):
            self.view()
        self.assertEqual(self.api.writes, [])
