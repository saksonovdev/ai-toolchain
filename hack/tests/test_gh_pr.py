from copy import deepcopy
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
try:
    import gh_issues
    import gh_pr
    import gh_review
    import local_config
    from local_config import Failure
finally:
    sys.path.pop(0)


HEAD, BASE, MERGED = ("a" * 40, "b" * 40, "c" * 40)
TEST = "f" * 40
ROOT = "/repos/example/work"
PR = ROOT + "/pulls/3"
COMPARE = ROOT + f"/compare/main...{HEAD}"
DATA = dict(pr=3, issue=2, source="queue", snapshot="d" * 64, cleared=True, sha=HEAD)
PUBLISH = dict(DATA, branch="ai/test", title="Правка", change="add-test", checks="ok", gaps="нет")
REVIEW = dict(pr=3, independent=True, cleared=True, event="COMMENT", sha=HEAD, base_sha=BASE, body="Итог",
              comments=[dict(path="doc.md", line=4, body="Уточнить")])


def connection(*nodes):
    return dict(nodes=list(nodes), pageInfo=dict(hasNextPage=False), totalCount=len(nodes))


class Fixture:
    repo, repo_id = "example/work", 11
    review_app_id = 43
    bots = {"develop": dict(id=12, login="dev[bot]"), "code-review": dict(id=13, login="check[bot]")}

    def __init__(self):
        self.events = []
        self.writes = []
        self.repo_info = dict(id=11, full_name="Example/Work", default_branch="main", allow_rebase_merge=True)
        self.pr = dict(number=3, user=self.bots["develop"], state="open", merged=False,
                       head=dict(ref="ai/test", sha=HEAD, repo=self.repo_info),
                       base=dict(ref="main", sha=BASE, repo=self.repo_info),
                       body="Closes #2", draft=False, mergeable=True, rebaseable=True, mergeable_state="clean")
        self.issue = dict(number=2, id=22, state="open")
        self.links = connection(dict(number=3, repository=dict(databaseId=11)))
        self.open = [self.pr]
        self.main = dict(name="main", protected=True, commit=dict(sha=BASE))
        self.required = dict(strict=True, contexts=["lint", "code-review"], checks=[
            dict(context="lint", app_id=42), dict(context="code-review", app_id=self.review_app_id)])
        self.policy = dict(required_status_checks=self.required,
                           required_pull_request_reviews=dict(required_approving_review_count=1))
        self.rules = []
        self.lint = dict(id=1, name="lint", head_sha=HEAD, app=dict(id=42), status="completed", conclusion="success")
        self.review_run = dict(self.lint, id=3, name="code-review", app=dict(id=self.review_app_id))
        self.tests = dict(self.lint, name="tests", id=5)
        self.runs = dict(total_count=4, check_runs=[self.lint, dict(self.lint, id=2), self.review_run, self.tests])
        self.statuses = dict(total_count=0, sha=HEAD, statuses=[], state="pending")
        self.test_ref = dict(ref="refs/pull/3/merge", object=dict(type="commit", sha=TEST))
        self.test_commit = dict(sha=TEST, parents=[dict(sha=BASE), dict(sha=HEAD)])
        self.test_runs = dict(total_count=0, check_runs=[])
        self.test_statuses = dict(self.statuses, sha=TEST)
        self.reviews = [dict(id=55, user=self.bots["code-review"], state="APPROVED", commit_id=HEAD)]
        self.merged = dict(mergeCommit=dict(oid=MERGED), merged=True, headRefOid=HEAD)
        self.graph = dict(headRefOid=HEAD, baseRefOid=BASE, reviewDecision="APPROVED",
                          reviewThreads=connection(dict(isResolved=True)),
                          closingIssuesReferences=connection(dict(number=2, repository=dict(nameWithOwner=self.repo))))
        self.remote = dict(ref="refs/heads/ai/test", object=dict(type="commit", sha=HEAD))
        self.compare = dict(status="ahead", base_commit=dict(sha=BASE), total_commits=2, ahead_by=2,
                            commits=[dict(sha=oid, author=self.bots["develop"], committer=self.bots["develop"])
                                     for oid in ("e" * 40, HEAD)])
        self.results = {
            COMPARE: self.compare,
            ROOT: self.repo_info, PR: self.pr, ROOT + "/branches/main": self.main,
            ROOT + "/git/ref/heads/ai/test": self.remote,
            ROOT + "/branches/main/protection": self.policy,
            ROOT + "/git/ref/pull/3/merge": self.test_ref,
            ROOT + f"/git/commits/{TEST}": self.test_commit,
            ROOT + f"/commits/{TEST}/check-runs?filter=latest&per_page=100": self.test_runs,
            ROOT + f"/commits/{TEST}/status?per_page=100": self.test_statuses,
            ROOT + f"/commits/{HEAD}/check-runs?filter=latest&per_page=100": self.runs,
            ROOT + f"/commits/{HEAD}/status?per_page=100": self.statuses,
            ROOT + "/issues/2": self.issue,
        }
        self.merge_result = dict(sha=MERGED, merged=True)

    def authorize(self, api, data):
        assert api is self and data["issue"] == 2 and data["snapshot"] == DATA["snapshot"]
        self.events.append("authorize")
        return deepcopy(self.issue)

    def get(self, path):
        self.events.append(path)
        assert path in self.results, path
        return deepcopy(self.results[path])

    def pages(self, path):
        self.events.append(path)
        return deepcopy({PR + "/reviews": self.reviews, ROOT + "/pulls?state=open": self.open,
                         ROOT + "/rules/branches/main": self.rules}[path])

    def send(self, method, path, payload, expected=200):
        self.events.append(path)
        if path == "/graphql":
            if payload["query"] == gh_pr.REQUESTS:
                assert payload["variables"] == {"id": "PR_3"}
                return dict(data=dict(node=dict(id="PR_3", headRefOid=HEAD, baseRefOid=BASE,
                                                reviewRequests=connection(*self.requests))))
            if payload["query"] == gh_pr.REQUEST_REVIEW:
                self.writes.append(payload)
                if not getattr(self, "ignored", False):
                    self.requests.append({"requestedReviewer": {
                        "__typename": "Bot", "databaseId": 13, "login": "check[bot]"}})
                return dict(data=dict(requestReviewsByLogin=dict(pullRequest=dict(id="PR_3"))))
            assert method == "POST" and payload["variables"]["owner"] == "example"
            if payload["variables"]["number"] == 2:
                return dict(data=dict(repository=dict(issue=dict(closedByPullRequestsReferences=self.links))))
            if "mergeCommit" in payload["query"]:
                assert self.pr["merged"] and payload["variables"]["number"] == 3
                return dict(data=dict(repository=dict(pullRequest=deepcopy(self.merged))))
            return dict(data=dict(repository=dict(pullRequest=deepcopy(self.graph))))
        self.writes.append((method, path, payload, expected))
        if path == ROOT + "/check-runs":
            self.review_run.update(payload, conclusion=None)
            self.results[path + "/3"] = self.review_run
            return deepcopy(self.review_run)
        if path == PR + "/reviews":
            review = self.reviews[0]
            review.update(state=gh_review.STATES[payload["event"]], body=payload["body"])
            self.results[path + "/55"] = deepcopy(review)
            return deepcopy(review)
        if path == ROOT + "/check-runs/3":
            self.review_run.update(payload)
            return deepcopy(self.review_run)
        if path == PR + "/merge":
            self.pr.update(merged=True, state="closed", merged_by=self.bots["develop"])
            self.main["commit"]["sha"] = getattr(self, "after", self.merge_result["sha"])
            self.issue.update(state="closed")
            return self.merge_result
        self.pr.update(title=payload["title"], body=payload["body"])
        return {"number": 3}


class TestPR(unittest.TestCase):
    def setUp(self):
        self.api = Fixture()
        self.review = MagicMock(spec=gh_review)
        self.lock = self.review.locked.return_value
        self.journal = self.lock.__enter__.return_value
        modules = patch.dict(sys.modules, gh_review=self.review)
        modules.start()
        self.addCleanup(modules.stop)
        history = patch.object(gh_pr.gh_history, "verify")
        self.history = history.start()
        self.addCleanup(history.stop)
        mock = patch.object(gh_issues, "authorize", side_effect=self.api.authorize)
        self.authorize = mock.start()
        self.addCleanup(mock.stop)

    def thread_case(self):
        self.api.pr["node_id"] = "PR"
        self.api.reviews.insert(0, dict(id=45, user=self.api.bots["code-review"], state="CHANGES_REQUESTED"))
        self.comment = dict(id=77, node_id="C", user=self.api.bots["code-review"], pull_request_review_id=45)
        self.api.results[ROOT + "/pulls/comments/77"] = self.comment
        self.journal.latest.return_value = dict(status="success", event="APPROVE", head=HEAD, base=BASE)
        self.thread = dict(id="T", viewerCanResolve=True, isResolved=False, comments=connection(dict(id="C")))
        self.api.graph.update(id="PR", state="OPEN", reviewThreads=connection(self.thread))
        original = self.api.send

        def send(method, path, payload):
            if payload["query"] == gh_pr.RESOLVE:
                self.assertEqual(payload["variables"], {"id": "T"})
                self.api.writes.append(payload)
                if getattr(self, "lost", False):
                    raise Failure("lost")
                self.thread["isResolved"] = True
                return dict(data=dict(resolveReviewThread=dict(thread=dict(id="T", isResolved=True))))
            return original(method, path, payload)

        self.api.send = send
        self.input = dict(DATA, independent=True, fixed=True, comment_id=77, base_sha=BASE)

    def resolve(self):
        return gh_pr.run(self.api, "issue-resolve-thread", self.input)

    def test_resolve_only_once(self):
        self.thread_case()
        self.assertEqual(self.resolve()["status"], "resolved")
        self.assertEqual(self.resolve()["status"], "unchanged")
        self.assertEqual(len(self.api.writes), 1)

    def test_author_cannot_resolve(self):
        self.thread_case()
        self.thread["viewerCanResolve"] = False
        with self.assertRaisesRegex(Failure, "develop.*viewerCanResolve"):
            self.resolve()
        self.assertFalse(self.api.writes)

    def test_refuse_unsafe_resolution(self):
        self.thread_case()
        for obj, change in [(self.comment, dict(user=self.api.bots["develop"])),
                            (self.comment, dict(in_reply_to_id=5)), (self.input, dict(fixed=False)),
                            (self.thread, dict(comments=connection(dict(id="C"), dict(id="D")))),
                            (self.api.graph, dict(baseRefOid=HEAD)), (self.api.graph, dict(headRefOid=BASE)),
                            (self.journal.latest.return_value, dict(status="pending")),
                            (self.thread, dict(viewerCanResolve=False))]:
            with self.subTest(change=change), patch.dict(obj, change), self.assertRaises(Failure):
                self.resolve()
        self.authorize.side_effect = Failure("stale")
        with self.assertRaisesRegex(Failure, "stale"):
            self.resolve()
        self.assertFalse(self.thread["isResolved"])

    def test_unconfirmed_resolution(self):
        self.thread_case()
        self.lost = True
        with self.assertRaisesRegex(Failure, "Сверьте обсуждение"):
            self.resolve()
        self.assertEqual(len(self.api.writes), 1)

    def request_review(self):
        self.api.pr["node_id"] = "PR_3"
        return gh_pr.run(self.api, "request-review", dict(DATA, base_sha=BASE))

    def test_additive_request_once(self):
        self.journal.latest.return_value = None
        self.api.requests = [{"requestedReviewer": {"__typename": "Team"}}]
        for _ in range(2):
            self.assertEqual(self.request_review(), {"pr": 3, "status": "requested"})
        self.assertEqual(len(self.api.writes), 1)
        self.assertEqual(self.api.writes[0]["variables"], {"id": "PR_3", "login": "check[bot]"})
        self.assertIn("union:true", self.api.writes[0]["query"])
        self.assertEqual(self.authorize.call_count, 2)

    def test_request_refuses_wrong_issue_stale_snapshot_and_ignored_bot(self):
        self.api.requests = []
        self.journal.latest.return_value = None
        self.api.pr["body"] = "Closes #1"
        with self.assertRaises(Failure):
            self.request_review()
        self.api.pr["body"] = "Closes #2"
        self.authorize.side_effect = Failure("stale")
        with self.assertRaisesRegex(Failure, "stale"):
            self.request_review()
        self.assertFalse(self.api.writes)
        self.authorize.side_effect = self.api.authorize
        self.api.ignored = True
        self.api.pr["requested_reviewers"] = [self.api.bots["code-review"]]
        with self.assertRaisesRegex(Failure, "Сверьте запросы"):
            self.request_review()

    def test_explicit_review_rejection_labels_pr_only(self):
        self.check_review_fallback(rejected=True)

    def test_confirmed_empty_review_request_labels_pr_only(self):
        self.check_review_fallback(rejected=False)

    def check_review_fallback(self, rejected):
        self.api.requests = []
        self.api.pr["requested_reviewers"] = []
        self.api.ignored = True
        self.journal.latest.return_value = None
        original = self.api.send
        pages = self.api.pages
        path = ROOT + "/issues/3/labels"
        labels = [{"name": "human"}]
        self.api.pages = lambda p: labels if p == path else pages(p)

        def send(method, target, payload, expected=200):
            if rejected and payload.get("query") == gh_pr.REQUEST_REVIEW:
                raise gh_pr.Rejected("422")
            if target == path:
                self.api.writes.append((method, target, payload))
                labels.append({"name": "agent:code-review"})
                return labels
            return original(method, target, payload, expected)

        self.api.send = send
        self.assertEqual(self.request_review(), {"pr": 3, "status": "labeled", "label": "agent:code-review"})
        self.assertEqual(self.api.writes[-1], ("POST", path, {"labels": ["agent:code-review"]}))
        self.assertEqual(len(self.api.writes), 1 if rejected else 2)
        self.assertEqual(self.authorize.call_count, 2)

    def test_reviewed_revision_and_pending_journal(self):
        self.api.requests = []
        self.journal.latest.return_value = dict(status="pending")
        with self.assertRaises(Failure):
            self.request_review()
        # Подготовленное завершение — тоже незавершённое ревью.
        self.journal.latest.return_value = dict(status="finishing")
        with self.assertRaises(Failure):
            self.request_review()
        self.journal.latest.return_value = dict(status="success", head=HEAD, base=BASE, review_id=55)
        self.assertEqual(self.request_review()["status"], "reviewed")
        self.review.reread.assert_called_once()
        self.assertFalse(self.api.writes)
        self.journal.latest.return_value["base"] = TEST
        self.assertEqual(self.request_review()["status"], "requested")

    def reject(self, command, data):
        with self.assertRaises(Failure):
            gh_pr.run(self.api, command, data)
        self.assertFalse(self.api.writes)

    def test_create(self):
        self.api.open.clear()
        self.api.links = connection()
        data = PUBLISH.copy()
        del data["pr"]
        self.assertEqual(gh_pr.run(self.api, "pr", data), {"pr": 3, "sha": HEAD})
        self.authorize.assert_called_once_with(self.api, data)
        method, path, payload, status = self.api.writes[0]
        self.assertEqual((method, path, status), ("POST", ROOT + "/pulls", 201))
        self.assertEqual((payload["head"], payload["base"]), ("ai/test", "main"))
        self.assertEqual(payload["body"], f"Closes #2\n\nOpenSpec: https://github.com/example/work/tree/"
                         f"{HEAD}/openspec/changes/add-test\n\nПроверки: ok\n\nОграничения: нет")
        self.assertEqual(self.api.events[-3:], ["authorize", path, PR])

    def test_update(self):
        gh_pr.run(self.api, "pr", PUBLISH)
        method, path, payload, status = self.api.writes[0]
        self.assertEqual((method, path, status), ("PATCH", PR, 200))
        self.assertEqual(set(payload), {"title", "body"})
        self.assertEqual(self.api.events[-3:], ["authorize", PR, PR])

    def test_metadata_and_duplicate(self):
        for bad in (dict(branch="main"), dict(sha="bad"), dict(change="../foo"), dict(gaps="Closes #4"),
                    dict(title="x\nFixes #9"), dict(checks="https://github.com/example/work/issues/4")):
            self.reject("pr", dict(PUBLISH, **bad))
        self.reject("pr", {k: v for k, v in PUBLISH.items() if k != "pr"})
        self.api.open.append(dict(self.api.pr, number=5))
        self.reject("pr", PUBLISH)

    def test_wrong_remote_sha(self):
        self.api.open.clear()
        self.api.links = connection()
        self.api.remote["object"]["sha"] = BASE
        self.reject("pr", {k: v for k, v in PUBLISH.items() if k != "pr"})

    def test_not_own_or_incorrect_target(self):
        self.api.pr["user"] = dict(id=34, login="dev[bot]")
        self.reject("pr", PUBLISH)
        self.reject("merge", DATA)
        self.api.pr["user"] = self.api.bots["develop"]
        self.api.pr["base"]["ref"] = "dev"
        self.reject("pr", PUBLISH)
        self.reject("merge", DATA)

    def reject_branch(self):
        self.reject("pr", PUBLISH)
        self.reject("merge", DATA)
        with patch.object(self.api, "open", []), patch.object(self.api, "links", connection()):
            self.reject("pr", {k: v for k, v in PUBLISH.items() if k != "pr"})

    def test_foreign_branch_commit(self):
        for commit in self.api.compare["commits"]:
            for field in ("author", "committer"):
                for user in (dict(id=77, login="dev[bot]"), dict(id=12, login="other"), None):
                    with self.subTest(sha=commit["sha"], field=field, user=user), patch.dict(commit, {field: user}):
                        self.reject_branch()

    def test_incomplete_or_inconsistent_comparison(self):
        first, tip = self.api.compare["commits"]
        for bad in (dict(commits=[tip]), dict(total_commits=3), dict(ahead_by=3),
                    dict(commits=[tip, tip]), dict(commits=[tip, first]), dict(base_commit=dict(sha=MERGED)),
                    dict(commits=[], total_commits=0, ahead_by=0), dict(status="behind")):
            with self.subTest(bad=bad), patch.dict(self.api.compare, bad):
                self.reject_branch()
        del self.api.compare["total_commits"]
        self.reject_branch()

    def test_review_under_lock(self):
        result = gh_pr.run(self.api, "review", REVIEW)
        self.assertIs(result, self.review.publish.return_value)
        self.review.locked.assert_called_once_with(self.api)
        self.review.publish.assert_called_once_with(self.api, REVIEW, self.journal)
        self.lock.__exit__.assert_called_once_with(None, None, None)
        self.authorize.assert_not_called()

    def use_real_journal(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(directory.name)
        checkout = patch.object(local_config, "require_checkout")
        checkout.start()
        self.addCleanup(checkout.stop)
        sys.modules["gh_review"] = gh_review

    def test_published_review_and_merge(self):
        self.use_real_journal()
        self.reject("merge", DATA)
        gh_pr.run(self.api, "review", dict(REVIEW, event="APPROVE"))
        self.api.writes.clear()
        reread = self.api.results[PR + "/reviews/55"]
        with patch.dict(reread, state="DISMISSED"):
            self.reject("merge", DATA)
        with gh_review.locked(self.api) as journal:
            other = dict(journal.latest(3), pr=4)
        with patch.dict(self.api.review_run, external_id=gh_review.external_id(self.api, other)):
            self.reject("merge", DATA)
        self.api.events.clear()
        gh_pr.run(self.api, "merge", DATA)
        self.assertEqual(self.api.events.count(PR + "/reviews/55"), 2)

    def test_review_any_internal_branch(self):
        self.use_real_journal()
        self.api.pr["user"] = dict(id=34, login="human")
        self.api.pr["head"]["ref"] = "topic"
        self.api.pr["base"]["ref"] = "next"
        for event in ("APPROVE", "COMMENT", "REQUEST_CHANGES"):
            result = gh_pr.run(self.api, "review", dict(REVIEW, event=event))
            self.assertEqual(result["review"], 55)
            method, path, payload, status = self.api.writes[-2]
            self.assertEqual((method, path, status), ("POST", PR + "/reviews", 200))
            self.assertEqual((payload["commit_id"], payload["event"]), (HEAD, event))
            self.assertTrue(payload["body"].startswith("Итог\n\n"))
            self.assertEqual(payload["comments"], [dict(REVIEW["comments"][0], side="RIGHT")])
        self.authorize.assert_not_called()

    def test_review_reject(self):
        self.use_real_journal()
        for bad in (dict(independent=1), dict(cleared=False), dict(event="PENDING"),
                    dict(sha=BASE), dict(comments=[dict(path="x", body="x", line=True)])):
            self.reject("review", dict(REVIEW, **bad))
        self.api.pr["head"]["repo"] = dict(self.api.repo_info, id=18)
        self.reject("review", REVIEW)

    def test_locked_before_admission(self):
        self.lock.__enter__.side_effect = Failure("Занято")
        self.reject("review", REVIEW)
        self.reject("merge", DATA)
        self.authorize.assert_not_called()
        self.review.publish.assert_not_called()

    def test_foreign_repo(self):
        self.api.pr["head"]["repo"] = dict(self.api.repo_info, id=18)
        for command, data in (("pr", PUBLISH), ("merge", DATA)):
            self.reject(command, data)

    def test_merge(self):
        result = gh_pr.run(self.api, "merge", DATA)
        self.assertEqual(json.loads(json.dumps(result))["merge_commit_sha"], MERGED)
        self.assertEqual(self.api.writes, [("PUT", PR + "/merge", dict(sha=HEAD, merge_method="rebase"), 200)])
        self.assertEqual(self.api.events[0], "authorize")
        self.assertEqual(self.api.events[-6:], ["authorize", PR + "/merge", ROOT + "/branches/main",
                                              PR, "/graphql", ROOT + "/issues/2"])
        self.review.locked.assert_called_once_with(self.api)
        self.lock.__exit__.assert_called_once_with(None, None, None)
        self.assertEqual(self.review.verify.call_args_list, [
            call(self.api, DATA, BASE, self.journal, self.api.review_run, self.api.reviews[-1])] * 2)
        self.assertEqual(self.api.events.count(PR + "/reviews"), 2)
        self.assertEqual(self.api.events.count(COMPARE), 2)
        self.assertEqual(self.authorize.call_count, 2)

    def test_merge_fail_closed(self):
        cases = [
            ("main", dict(protected=False)), ("pr", dict(draft=True)), ("pr", dict(mergeable=None)),
            ("pr", dict(rebaseable=False)), ("pr", dict(mergeable_state="behind")),
            ("pr", dict(body="Closes #23")), ("repo_info", dict(default_branch="next")),
            ("required", dict(contexts=[], checks=[])), ("required", dict(checks=[])),
            ("required", dict(strict=False)), ("required", dict(strict=1)),
            ("policy", dict(required_pull_request_reviews=None)),
            ("test_ref", dict(ref="refs/pull/5/merge")), ("test_ref", dict(object=dict(type="tag", sha=TEST))),
            ("test_commit", dict(sha=HEAD)), ("test_commit", dict(parents=[dict(sha=HEAD), dict(sha=BASE)])),
            ("test_commit", dict(parents=[dict(sha=MERGED), dict(sha=HEAD)])),
            ("test_runs", dict(total_count=1)), ("test_statuses", dict(sha=HEAD)),
            ("runs", dict(total_count=2)), ("runs", dict(total_count=True)),
            ("statuses", dict(total_count=1)), ("statuses", dict(sha=BASE)),
            ("graph", dict(reviewDecision="CHANGES_REQUESTED")), ("graph", dict(reviewDecision="REVIEW_REQUIRED")),
            ("graph", dict(headRefOid=BASE)),
            ("graph", dict(reviewThreads=connection(dict(isResolved=False)))),
            ("graph", dict(reviewThreads=dict(connection(), pageInfo=dict(hasNextPage=True)))),
            ("graph", dict(closingIssuesReferences=connection())),
        ]
        for key, bad in cases:
            with self.subTest(key=key, bad=bad), patch.dict(getattr(self.api, key), bad):
                self.reject("merge", DATA)

    def test_reviews(self):
        for bad in (dict(user=dict(id=99, login="check[bot]")), dict(commit_id=BASE),
                    dict(state="DISMISSED"), dict(state="COMMENTED")):
            with patch.dict(self.api.reviews[0], bad):
                self.reject("merge", DATA)
        self.api.reviews.append(dict(state="CHANGES_REQUESTED", user=dict(id=88)))
        self.reject("merge", DATA)

    def test_last_bot_review_checked_again(self):
        approval = self.api.reviews[0]
        self.api.reviews.extend([dict(approval, id=56), dict(state="COMMENTED", user=dict(id=88))])
        self.review.verify.side_effect = [None, Failure("Отзыв отменён")]
        self.reject("merge", DATA)
        self.assertEqual(self.review.verify.call_args_list, [
            call(self.api, DATA, BASE, self.journal, self.api.review_run, self.api.reviews[1])] * 2)

    def test_decision_requires_explicit_zero(self):
        self.api.graph["reviewDecision"] = None
        for count in (1, False, -1, 7, None, "0"):
            with self.subTest(count=count), patch.dict(self.api.policy["required_pull_request_reviews"],
                                                       required_approving_review_count=count):
                self.reject("merge", DATA)
        self.api.policy["required_pull_request_reviews"]["required_approving_review_count"] = 0
        del self.api.graph["reviewDecision"]
        self.reject("merge", DATA)
        for decision in ("", "REVIEW_REQUIRED", "CHANGES_REQUESTED", "UNKNOWN"):
            self.api.graph["reviewDecision"] = decision
            self.reject("merge", DATA)
        self.api.graph["reviewDecision"] = None
        with patch.dict(self.api.reviews[0], state="DISMISSED"):
            self.reject("merge", DATA)
        gh_pr.run(self.api, "merge", DATA)

    def test_required_sources(self):
        lint, review = self.api.required["checks"]
        for entry in (lint, review):
            with patch.dict(self.api.required, contexts=[entry["context"]], checks=[entry]):
                self.reject("merge", DATA)
            for app in (None, True, -1, 0, 44, 43 if entry is lint else 42):
                with self.subTest(entry=entry, app=app), patch.dict(entry, app_id=app):
                    self.reject("merge", DATA)
        with patch.object(self.api, "review_app_id", 13):
            self.reject("merge", DATA)

    def test_review_must_be_unique_and_pinned(self):
        run = self.api.review_run
        for bad in (dict(app=dict(id=13)), dict(status="queued"), dict(conclusion="failure"),
                    dict(head_sha=TEST), dict(name="Code-Review"), dict(id=1)):
            with self.subTest(bad=bad), patch.dict(run, bad):
                self.reject("merge", DATA)
        with patch.dict(self.api.runs, check_runs=[self.api.lint, self.api.tests, run, dict(run, id=4)]):
            self.reject("merge", DATA)
        self.api.statuses.update(total_count=1, statuses=[dict(context="code-review", state="success")])
        self.reject("merge", DATA)
        self.api.runs.update(total_count=1, check_runs=[self.api.lint])
        self.reject("merge", DATA)

    def test_python_tests_required_even_with_successful_lint(self):
        for bad in (dict(name="other"), dict(status="in_progress"), dict(conclusion="failure"),
                    dict(conclusion="skipped"), dict(app=dict(id=43))):
            with self.subTest(bad=bad), patch.dict(self.api.tests, bad):
                self.reject("merge", DATA)

    def test_synthetic_merge_checks(self):
        lint = dict(self.api.lint, id=8, head_sha=TEST)
        self.api.test_runs.update(total_count=2, check_runs=[lint, dict(self.api.tests, head_sha=TEST)])
        for bad in (dict(app=dict(id=43)), dict(head_sha=HEAD), dict(status="in_progress"),
                    dict(conclusion="failure"), dict(name="other"), dict(name="code-review")):
            with self.subTest(bad=bad), patch.dict(lint, bad):
                self.reject("merge", DATA)
        with patch.dict(self.api.test_statuses, total_count=1, statuses=[dict(context="lint", state="pending")]):
            self.reject("merge", DATA)
        self.api.events.clear()
        gh_pr.run(self.api, "merge", DATA)
        self.assertEqual(self.api.events.count(ROOT + "/git/ref/pull/3/merge"), 2)

    def test_source_and_status(self):
        run = self.api.runs["check_runs"][0]
        for bad in (dict(app=dict(id=21)), dict(status="queued"), dict(conclusion="skipped"), dict(head_sha=BASE)):
            with patch.dict(run, bad):
                self.reject("merge", DATA)
        status = dict(context="lint", state="failure")
        self.api.statuses.update(statuses=[status], total_count=1)
        self.reject("merge", DATA)
        status["state"] = "success"
        self.api.runs.update(check_runs=[self.api.review_run], total_count=1)
        self.reject("merge", DATA)
        self.api.required["checks"][0]["app_id"] = None
        self.reject("merge", DATA)

    def test_multiple_runs_from_required_app(self):
        gh_pr.run(self.api, "merge", DATA)
        self.assertEqual(self.api.writes, [("PUT", PR + "/merge", dict(sha=HEAD, merge_method="rebase"), 200)])

    def test_multiple_runs_require_every_result(self):
        first = dict(self.api.runs["check_runs"][0], id=1)
        second = dict(first, id=2)
        for bad in (dict(id=1), dict(app=None), dict(app=dict(id=43)), dict(head_sha=BASE),
                    dict(name="Lint"), dict(status="queued"), dict(conclusion="failure"),
                    dict(conclusion="skipped"), dict(conclusion="cancelled")):
            for reverse in (False, True):
                with self.subTest(bad=bad, reverse=reverse), patch.dict(second, bad):
                    self.api.runs["check_runs"] = ([second, first] if reverse else [first, second]) + [
                        self.api.review_run, self.api.tests]
                    self.reject("merge", DATA)
        for app_id in (None, -1):
            with patch.dict(self.api.required["checks"][0], app_id=app_id):
                self.reject("merge", DATA)
        self.api.statuses.update(total_count=1, statuses=[dict(context="lint", state="failure")])
        self.reject("merge", DATA)

    def test_additional_rules(self):
        self.api.rules.append(dict(type="required_status_checks", parameters=dict(
            required_status_checks=[dict(context="lint", integration_id=87)])))
        self.reject("merge", DATA)
        self.api.rules[:] = [dict(type="workflows")]
        self.reject("merge", DATA)

    def test_unknown_rule(self):
        self.api.rules.append(dict(type="future_required_gate"))
        self.reject("merge", DATA)

    def test_supported_rule(self):
        self.api.rules.append(dict(type="required_status_checks", parameters=dict(
            required_status_checks=[dict(context="lint", integration_id=42)])))
        gh_pr.run(self.api, "merge", DATA)

    def test_incomplete_protection(self):
        del self.api.required["checks"][0]["app_id"]
        self.reject("merge", DATA)

    def test_incomplete_page(self):
        with patch.object(self.api, "pages", side_effect=Failure("Неполная страница")):
            self.reject("merge", DATA)

    def test_changed_snapshot(self):
        original = self.api.get

        def changed(path):
            result = original(path)
            if path == PR:
                self.api.pr["title"] = "Новое название"
            return result

        self.api.get = changed
        self.reject("merge", DATA)

    def test_revoked(self):
        self.authorize.side_effect = [self.api.issue, Failure("Пауза")]
        self.reject("merge", DATA)
        self.authorize.side_effect = Failure("Пауза")
        self.reject("pr", PUBLISH)

    def test_merge_rate_limit_preserves_warning_and_delay(self):
        with patch.object(gh_pr, "graphql_pull", side_effect=gh_pr.RateLimited("Подождите 45 с.")):
            with patch.object(gh_pr, "gates", return_value=((BASE, TEST), ())):
                with self.assertRaisesRegex(Failure, "не подтверждено.*45 с"):
                    gh_pr.run(self.api, "merge", DATA)
        self.assertEqual(len(self.api.writes), 1)

    def test_synthetic_merge_result_never_retried(self):
        self.api.merge_result["sha"] = TEST
        self.api.merged["mergeCommit"]["oid"] = TEST
        with self.assertRaisesRegex(Failure, "не подтверждено"):
            gh_pr.run(self.api, "merge", DATA)
        self.assertEqual(self.api.main["commit"]["sha"], TEST)
        self.assertEqual(self.api.writes, [("PUT", PR + "/merge", dict(sha=HEAD, merge_method="rebase"), 200)])

    def test_unconfirmed_merge_never_retried(self):
        self.api.merge_result["sha"] = BASE
        with self.assertRaisesRegex(Failure, "не подтверждено"):
            gh_pr.run(self.api, "merge", DATA)
        self.assertEqual(len(self.api.writes), 1)

    def test_result_missing_from_main(self):
        self.api.after = BASE
        with self.assertRaisesRegex(Failure, "не подтверждено"):
            gh_pr.run(self.api, "merge", DATA)
        self.assertEqual(len(self.api.writes), 1)

    def test_unconfirmed_graphql_merge(self):
        for bad in (dict(mergeCommit=dict(oid=TEST)), dict(mergeCommit=None), dict(merged=False),
                    dict(headRefOid=BASE)):
            api = Fixture()
            api.merged.update(bad)
            with self.subTest(bad=bad), patch.object(gh_issues, "authorize", side_effect=api.authorize):
                with self.assertRaisesRegex(Failure, "не подтверждено"):
                    gh_pr.run(api, "merge", DATA)
                self.assertEqual(len(api.writes), 1)

    def test_unconfirmed_history_blocks_publication(self):
        self.history.side_effect = Failure("Нет истории")
        self.reject("pr", PUBLISH)
        self.reject("merge", DATA)
