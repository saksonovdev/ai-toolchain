"""Q4–Q5: настоящий диспетчер и журналы в одноразовом репозитории."""

from collections import Counter
from contextlib import ExitStack
from copy import deepcopy
import os
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

import test_gh_budget as budget_tests
import test_gh_issues as issues
import test_gh_pr as pulls
import agent_workflows as flow
import gh_api
import gh_audit
import gh_budget
import gh_issues
import gh_pr
import gh_runtime
import release
import workspace


ROOT = pulls.ROOT
ISSUE = ROOT + "/issues/2"
QUEUE = ROOT + "/issues?state=open"
NOW = 1_800_000_000


def git(*args):
    return subprocess.check_output(
        ["/usr/bin/git", *args], text=True,
        env={"PATH": "/usr/bin:/bin", "HOME": os.getcwd(), "GIT_CONFIG_NOSYSTEM": "1",
             "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_AUTHOR_NAME": "test", "GIT_COMMITTER_NAME": "test",
             "GIT_AUTHOR_EMAIL": "test@example.org", "GIT_COMMITTER_EMAIL": "test@example.org"},
    ).strip()


class MemoryBudget(gh_budget.Budget):
    """Стоимость запросов считаем без fsync на каждой странице стенда."""

    def __init__(self):
        self.state = gh_budget.core.new_state(NOW)

    def reserve(self, scope, *, role):
        row = gh_budget.core.reserve(self.state, scope, NOW, role)
        return gh_budget.Reservation(row, role)

    def complete(self, reservation, outcome):
        gh_budget.core.complete(self.state, reservation.data, outcome, NOW)
        reservation.completed = True


class Server(gh_runtime.GitHub):
    def __init__(self):
        self.budget = MemoryBudget()
        self.stage = "tick"
        self.calls = Counter()
        self.effects = []
        self.issue = dict(issues.Fixture().issue, number=2, id=22, assignees=[])
        self.reactions = []
        self.record = dict(repo="example/work", repo_id=11, owner_id=1, visibility="public",
                           origin="https://github.com/example/work.git", bots=deepcopy(pulls.Fixture.bots),
                           app_ids={"develop": "42", "code-review": "43"})
        self.cfg = dict(schema_version=1, workstation="test", repository={})
        self.facts = {
            role: dict(app_id=app_id, slug=role, installation_id=int(app_id), repository_id=11,
                       owner_id=1, repository_selection="selected", bot=self.record["bots"][role],
                       permissions={**gh_runtime.ROLES[role], **gh_runtime.ROLE_EXTRA[role]})
            for role, app_id in self.record["app_ids"].items()
        }
        gh_audit.confirm(self.cfg, self.record, self.facts)
        anonymous = gh_budget.core.entry_for(self.budget.state, gh_budget.ANONYMOUS, NOW)
        anonymous.update(remaining=0, reset=NOW + 3600, source="header")
        gh_budget.core.record_restriction(self.budget.state, gh_budget.ANONYMOUS, NOW + 3600,
                                          None, "remaining-zero", NOW)
        self.model = pulls.Fixture()
        self.model.main["commit"]["sha"] = git("rev-parse", "HEAD")
        self.model.links = pulls.connection()
        self.model.open.clear()

    def api(self, role="develop"):
        def guard():
            gh_audit.require_role_facts(gh_audit.require_confirmation(self.cfg, self.record),
                                        role, self.facts[role])
        guard()
        return gh_api.API(self.record, self, "fixture-credential", write_guard=guard,
                          budget_base="installation:" + self.record["app_ids"][role], budget_role=role)

    def call(self, step, method, path, credential, expected=200, payload=None, *,
             page=False, scope=None, reservation=None, role=None):
        assert credential and scope.startswith("installation:" + self.record["app_ids"][role] + ":")
        reservation.sent = True
        self.calls[self.stage, role, scope.split(":")[-1], path] += 1
        if method != "GET" and (path != "/graphql" or payload["query"].lstrip().startswith("mutation")):
            self.effects.append((role, method, path))
        value = self.respond(method, path, payload, expected)
        self.budget.complete(reservation, dict(kind="success", remaining=4000, reset=NOW + 3600))
        return (deepcopy(value), None) if page else deepcopy(value)

    def respond(self, method, path, payload, expected):
        model = self.model
        if path == QUEUE:
            return [self.issue]
        if path == ISSUE:
            return self.issue
        if path == ISSUE + "/reactions":
            return self.reactions
        if path == ISSUE + "/assignees":
            self.issue["assignees"].append(dict(self.record["bots"]["develop"], type="Bot"))
            return self.issue
        if path == ROOT + "/collaborators/example/permission":
            return dict(user=issues.OWNER, permission="admin")
        if path == "/graphql" and payload["query"] == gh_issues.LINKS:
            item = dict(id=self.issue["node_id"], closedByPullRequestsReferences=model.links)
            return dict(data=dict(repository=dict(databaseId=11, issue=item)))
        if path.endswith(("/timeline", "/comments", "/releases", "/tags?per_page=100",
                          "/releases?per_page=100", "/issues?state=open&per_page=100")):
            return []
        if path.endswith("/pulls") and method == "GET":
            return [model.pr]
        if method == "GET":
            if path == pulls.PR + "/reviews" and path + "/55" not in model.results:
                return []
            return model.get(path) if path in model.results else model.pages(path)
        with patch.multiple(pulls, HEAD=model.pr["head"]["sha"], BASE=model.pr["base"]["sha"]):
            result = model.send(method, path, payload, expected)
        if path == ROOT + "/pulls":
            model.open.append(model.pr)
            model.links = pulls.connection(dict(number=3, state="OPEN", repository=dict(databaseId=11)))
        if path == pulls.PR + "/merge":
            assert payload["merge_method"] == "rebase"
            self.issue.update(state="closed", state_reason="completed")
        return result

    def implement(self):
        base = git("rev-parse", "HEAD")
        Path("example").write_text("ok\n")
        git("add", "example")
        tree = git("write-tree")
        head = git("commit-tree", tree, "-p", base, "-m", "change")
        merged = git("commit-tree", tree, "-p", base, "-m", "rebased")
        git("restore", "--staged", "example")
        Path("example").unlink()
        git("branch", "ai/2", head)
        with patch.multiple(pulls, BASE=base, HEAD=head, MERGED=merged,
                            COMPARE=ROOT + "/compare/main..." + head):
            model = self.model = pulls.Fixture()
        model.open.clear()
        model.links = pulls.connection()
        model.requests = []
        model.pr.update(id=3, node_id="PR_3", updated_at=issues.at(2), comments=0, review_comments=0)
        model.pr["head"]["ref"] = "ai/2"
        model.pr["user"] = dict(model.pr["user"], type="Bot")
        model.reviews[0]["user"] = dict(model.reviews[0]["user"], type="Bot")
        model.remote["ref"] = "refs/heads/ai/2"
        model.results[ROOT + "/git/ref/heads/ai/2"] = model.remote
        model.compare.update(total_commits=1, ahead_by=1, commits=model.compare["commits"][-1:])
        return head


class SchedulerBudget(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(budget_tests.checkout())
        stack.enter_context(patch("time.time", return_value=NOW))
        git("symbolic-ref", "HEAD", "refs/heads/main")
        git("add", ".gitignore")
        git("commit", "-qm", "base")
        self.server = Server()
        self.api = self.server.api()
        self.base = git("rev-parse", "HEAD")
        self.state = dict(enabled=True, last_main=self.base)
        stack.enter_context(patch.object(workspace, "REPO", self.api.repo))

    def react(self, user):
        self.server.reactions[:] = [dict(id=1, content="rocket", created_at=issues.at(1), user=user)]
        self.server.issue["reactions"] = dict(total_count=1, rocket=1)

    def test_tick_and_revocation(self):
        self.server.issue["reactions"]["rocket"] = 0
        for expected in ((1, 0), (7, 1)):
            self.server.calls.clear()
            self.assertEqual(workspace.tick(self.api, self.state, self.base), "empty")
            calls = self.server.calls
            self.assertEqual(calls["tick", "develop", "rest", QUEUE], 1)
            self.assertEqual(tuple(sum(n for (_, _, r, _), n in calls.items() if r == resource)
                                   for resource in ("rest", "graphql")), expected)
            self.react(issues.OTHER)
        self.react(issues.OWNER)
        selected, _ = flow.select(self.api)
        self.react(issues.OTHER)
        with self.assertRaises(gh_api.Failure):
            gh_issues.run(self.api, "assign", dict(selected, source="queue", cleared=True))
        self.assertFalse(self.server.effects)

    def test_background_deferral_keeps_mandatory_checks_available(self):
        budget = self.server.budget = gh_budget.Budget()
        scope = "installation:42:rest"
        budget.complete(budget.reserve(scope), dict(kind="success", remaining=101, reset=NOW + 600))
        self.server.issue["reactions"]["rocket"] = 0
        self.state["last_main"] = "old"
        with patch.object(workspace, "notify") as notify:
            budget.complete(budget.reserve(scope), dict(kind="success", remaining=100, reset=NOW + 600))
            self.assertFalse(workspace.observations_available(self.api))
            with self.assertRaises(gh_budget.ObservationDeferred):
                workspace.tick(self.api, self.state, self.base)
            self.assertFalse(self.server.calls)
            self.assertEqual(self.state["last_main"], "old")
            notify.assert_not_called()
        self.assertEqual(flow.clean_main(self.api), self.base)

    def test_observations_available_uses_fresh_snapshot_time(self):
        budget = self.server.budget = gh_budget.Budget()
        scope = "installation:42:rest"
        budget.complete(budget.reserve(scope), dict(kind="success", remaining=1000, reset=NOW + 600))
        with patch.object(budget, "snapshot", wraps=budget.snapshot) as snapshot:
            self.assertTrue(workspace.observations_available(self.api))
            snapshot.assert_called_once_with()

    def test_cycle(self):
        self.react(issues.OWNER)
        server = self.server
        with patch.object(workspace, "notify") as notify, \
                patch.object(workspace, "spec_gate", return_value="ready"):
            self.assertEqual(workspace.tick(self.api, self.state, self.base), "scheduled")
            notify.assert_called_once()
        server.stage = "dispatch"
        with patch.object(gh_pr.gh_history, "verify"):
            result = flow.handle(self.api, "implement-issue", {}, launch=self.launch)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(flow.handle(self.api, "attempt-status", {})["status"], "idle")
        server.stage = "release"
        tip = flow.clean_main(self.api)
        server.model.main["protection"] = dict(required_status_checks=dict(checks=[
            dict(context="lint", app_id=15368), dict(context="code-review", app_id=43)]))
        server.model.results[ROOT + f"/commits/{tip}/check-runs?per_page=100"] = dict(
            total_count=1, check_runs=[dict(server.model.lint, head_sha=tip, app=dict(id=15368))])
        with patch.object(release, "editorial", return_value=dict(pending_notes=[], pending_pages=[],
                                                                 pending_plan=[])):
            report, _ = release.assess(self.api, {})
        self.assertEqual((report["sha"], report["ci"], report["candidate"]), (tip, True, release.TAG))
        self.assertEqual(server.effects, [
            ("develop", "POST", ISSUE + "/assignees"), ("develop", "POST", ROOT + "/pulls"),
            ("develop", "POST", "/graphql"), ("code-review", "POST", ROOT + "/check-runs"),
            ("code-review", "POST", pulls.PR + "/reviews"), ("code-review", "PATCH", ROOT + "/check-runs/3"),
            ("develop", "PUT", pulls.PR + "/merge")])
        self.assertEqual(server.budget.state["scopes"][gh_budget.ANONYMOUS]["sent"], 0)
        costs = Counter()
        for (stage, role, resource, _), n in server.calls.items():
            costs[stage, role, resource] += n
        for (stage, role, resource), count in costs.items():
            with self.subTest(stage=stage, role=role, resource=resource):
                self.assertLessEqual(count, gh_budget.RESERVE[resource])

    def launch(self, state):
        server = self.server
        server.stage = "assign"
        data = dict(issue=2, source="queue", cleared=True, snapshot=state["snapshot"])
        gh_issues.run(self.api, "assign", data)
        head = server.implement()
        server.stage = "pr"
        data.update(sha=head, branch="ai/2", title="Правка", change="add-test", checks="ok", gaps="нет")
        data["snapshot"] = gh_issues.inspect_issue(self.api, data)["snapshot"]
        data.update(gh_pr.run(self.api, "pr", data), base_sha=self.base)
        for command in ("request-review", "review", "merge"):
            server.stage = command
            api = server.api("code-review") if command == "review" else self.api
            data["snapshot"] = gh_issues.inspect_issue(api, data)["snapshot"]
            if command == "review":
                gh_issues.authorize(api, data)
                gh_pr.run(api, command, dict(data, independent=True, event="APPROVE", body="OK", comments=[]))
            else:
                gh_pr.run(api, command, data)
        server.stage = "confirm"
        git("merge", "--ff-only", "-q", server.model.main["commit"]["sha"])
        self.assertEqual(git("rev-parse", "HEAD^{tree}"), git("rev-parse", "ai/2^{tree}"))
