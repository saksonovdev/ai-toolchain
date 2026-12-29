"""Проверяем HTTP и страницы на искусственных ответах, без сетевых соединений."""

import importlib.util
import json
from pathlib import Path
import unittest
from unittest.mock import Mock, patch


SPEC = importlib.util.spec_from_file_location(
    "gh_runtime", Path(__file__).resolve().parents[1] / "scripts" / "gh_runtime.py",
)
gh = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(gh)
from gh_api import API, Rejected


TOKEN = "ghs_synthetic-not-a-credential"
PATH = "/repos/example/work/issues?state=open"


def response(body, link=None, status=200):
    headers = [] if link is None else [("Link", link)]
    reply = Mock(status=status, length=0)
    reply.getheaders.return_value = headers
    reply.read.return_value = json.dumps(body).encode()
    return reply


def link(page, rel="next"):
    return f'<https://api.github.com/repositories/20/issues?page={page}&state=open>; rel="{rel}"'


class TransportTests(unittest.TestCase):
    def setUp(self):
        context = patch.object(gh, "connection")
        self.http = context.start().return_value.__enter__.return_value
        self.addCleanup(context.stop)
        client = object.__new__(gh.GitHub)
        client.tls = object()
        record = {"repo": "example/work", "repo_id": 20, "owner_id": 9, "bots": {},
                  "app_ids": {"develop": "11", "code-review": "12"}}
        self.api = API(record, client, TOKEN)
        self.record = record

    def test_approvers_default_and_validation(self):
        self.assertEqual(self.api.approvers, [])
        entries = [{"github_id": "7", "permissions": ["approve-development"]}]
        self.assertEqual(API(self.record, None, TOKEN, approvers=entries).approvers, entries)
        for invalid in (None, {}, [dict(entries[0], github_id="9")]):
            with self.subTest(invalid=invalid), self.assertRaises(gh.Failure):
                API(self.record, None, TOKEN, approvers=invalid)

    def test_only_explicit_assignment_403_allows_fallback(self):
        for reason in ("Forbidden", "You have exceeded a secondary rate limit.", "Unknown"):
            reply = response({"message": reason}, status=403)
            reply.getheaders.return_value = [("X-RateLimit-Remaining", "20")]
            self.http.getresponse.return_value = reply
            with self.assertRaises(gh.Failure) as failure:
                self.api.send("POST", "/repos/example/work/issues/6/assignees", {})
            self.assertEqual(isinstance(failure.exception, gh.Forbidden), reason == "Forbidden")

    def test_explicit_review_denial_only(self):
        error = {"type": "FORBIDDEN", "path": ["requestReviewsByLogin"]}
        body = {"errors": [error], "data": {"requestReviewsByLogin": None}}
        payload = {"query": "\nmutation($id:ID!) { requestReviewsByLogin }"}
        self.http.getresponse.return_value = response(body)
        with self.assertRaises(gh.Forbidden):
            self.api.send("POST", "/graphql", payload)
        for variant in (dict(body, data=None), dict(body, data={"requestReviewsByLogin": {}}),
                        dict(body, errors=[dict(error, type="RATE_LIMITED")])):
            self.http.getresponse.return_value = response(variant)
            with self.assertRaises(gh.Failure) as failure:
                self.api.send("POST", "/graphql", payload)
            self.assertNotIsInstance(failure.exception, gh.Forbidden)

    def test_only_explicit_post_422_is_rejected(self):
        path = "/repos/example/work/check-runs"
        rejected = response({"message": TOKEN}, status=422)
        self.http.getresponse.return_value = rejected
        with self.assertRaises(Rejected) as failure:
            self.api.send("POST", path, {}, expected=201)
        self.assertNotIn(TOKEN, str(failure.exception))
        rejected.read.assert_not_called()
        for method, result in (("GET", rejected), ("POST", response({}, status=503)),
                               ("POST", OSError("422")), ("POST", response([], status=201))):
            self.http.getresponse.side_effect = [result]
            with self.subTest(method=method, result=result), self.assertRaises(gh.Failure) as failure:
                self.api.send(method, path, {}, expected=201)
            self.assertNotIsInstance(failure.exception, Rejected)

    def test_follows_page_numbers_not_urls(self):
        self.http.getresponse.side_effect = [
            response([{"id": 1}], link(2) + ", " + link(3, "last")),
            response([{"id": 2}], link(1, "prev") + ", " + link(3)),
            response([{"id": 3}], link(2, "prev") + ", " + link(1, "first")),
        ]
        self.assertEqual(self.api.pages(PATH), [{"id": i} for i in range(1, 4)])
        for call, path in zip(self.http.request.call_args_list, [PATH, PATH + "&page=2", PATH + "&page=3"]):
            self.assertEqual(call.args, ("GET", path))
            self.assertEqual(call.kwargs["headers"]["Authorization"], "Bearer " + TOKEN)

    def test_issue_cursors(self):
        for count, size in ((31, 30), (101, 30), (101, 100)):
            path = PATH if size == 30 else PATH + "&per_page=100"
            rows = [{"id": i + 1} for i in range(count)]
            replies, paths = [], [path]
            for page, start in enumerate(range(0, count, size), 1):
                links = []
                if page > 1:
                    links.append(link(page - 1, "prev").replace(
                        "state=open", f"state=open&before=B{page}%3D&per_page={size}"))
                if start + size < count:
                    cursor = f"A{page}%2B%2F%3D"
                    links.append(link(page + 1).replace(
                        "state=open", f"state=open&after={cursor}&per_page={size}"))
                    paths.append(f"{path}&page={page + 1}&after={cursor}")
                replies.append(response(rows[start:start + size], ", ".join(links)))
            self.http.request.reset_mock()
            self.http.getresponse.side_effect = replies
            self.assertEqual(self.api.pages(path), rows)
            self.assertEqual([c.args[1] for c in self.http.request.call_args_list], paths)

    def test_rejects_bad_issue_cursors(self):
        first = link(2).replace("state=open", "state=open&after=A&per_page=30")
        prev = link(1, "prev").replace("state=open", "state=open&before=B&per_page=30")
        rows = [{"id": i + 1} for i in range(30)]
        for bad in (first.replace("20/", "21/"), first.replace("open", "closed"),
                    first.replace("30", "31"), first.replace("after", "before"),
                    first.replace("after=A", "after=A&after=B"), first.replace("=A", "=%26"),
                    first.replace("=A", "=")):
            self.http.getresponse.side_effect = [response(rows, bad)]
            with self.subTest(bad=bad), self.assertRaises(gh.Failure):
                self.api.pages(PATH)
        for final in (response([{"id": 31}]), response(rows[:1], prev),
                      response([{"id": 31}], link(1, "prev")),
                      response([{"id": i} for i in range(31, 61)],
                               prev + ", " + first.replace("page=2", "page=3"))):
            self.http.getresponse.side_effect = [response(rows, first), final]
            with self.assertRaises(gh.Failure):
                self.api.pages(PATH)

    def test_cannot_dispatch_to_unverified_endpoint_or_without_token(self):
        for path in ("https://api.github.com" + PATH, "/repos/example/work-2", PATH + TOKEN,
                     "/repos/example/work/%2e%2e/other", "/repos/example/work/issues\n", "//example.invalid"):
            with self.subTest(path=path), self.assertRaises(gh.Failure):
                self.api.get(path)
        self.api.token = None
        with self.assertRaises(gh.Failure):
            self.api.pages(PATH)
        self.http.request.assert_not_called()

    def test_rejects_partial_or_ambiguous_results(self):
        for bad in ("", "not a link", link(3), link(2, "last"), link(2) + ", " + link(2),
                    link(2).replace("api.github.com", "example.invalid"),
                    link(2).replace("20", "21"), link(2).replace("open", "closed"),
                    link(2).replace("page=2", "page=2&page=3")):
            with self.subTest(link=bad), self.assertRaises(gh.Failure):
                self.http.getresponse.side_effect = [response([{}], bad)]
                self.api.pages(PATH)
        for final in (response([{}]), response([{}], link(1, "prev")),
                      response([], link(1, "prev") + ", " + link(3)), response({}, status=503)):
            with self.assertRaises(gh.Failure):
                self.http.getresponse.side_effect = [
                    response([{}], link(2) + ", " + link(3, "last")), final,
                ]
                self.api.pages(PATH)

    def test_large_compare_only_with_bounded_complete_response(self):
        path = "/repos/example/work/compare/main..." + "a" * 40
        body = {"files": [{"patch": "x" * (1024 * 1024)}]}
        reply = response(body)
        self.http.getresponse.return_value = reply
        self.assertEqual(self.api.get(path), body)
        reply.read.assert_called_once_with(16 * 1024 * 1024 + 1)
        for other in (PATH, path + "/status"):
            with self.assertRaises(gh.Failure):
                self.api.get(other)
        reply.read.return_value = b" " * (16 * 1024 * 1024) + b"{}"
        with self.assertRaises(gh.Failure):
            self.api.get(path)
        self.http.getresponse.return_value = response(body, link(2))
        with self.assertRaises(gh.Failure):
            self.api.get(path)

    def test_response_shape_and_truncated_body(self):
        truncated = response([])
        truncated.length = 2
        for bad in (response([None]), response({}), truncated):
            self.http.getresponse.return_value = bad
            with self.assertRaises(gh.Failure):
                self.api.pages(PATH)
        self.http.getresponse.return_value = response({}, link(2))
        with self.assertRaises(gh.Failure):
            self.api.get(PATH)
        self.http.getresponse.return_value = response([])
        self.assertEqual(self.api.pages(PATH), [])
        self.assertEqual(self.api.send("POST", "/repos/example/work/issues/1/labels", {"labels": []}), [])

    def test_graphql_partial_data_is_not_success(self):
        for body in ({"data": None}, {"message": TOKEN}, {"data": {"repository": {}}, "errors": [TOKEN]}):
            self.http.getresponse.return_value = response(body)
            with self.assertRaises(gh.Failure) as failure:
                self.api.send("POST", "/graphql", {"query": "query {}"})
            self.assertNotIn(TOKEN, str(failure.exception))
        body = {"data": {"repository": {"databaseId": 20}}}
        self.http.getresponse.return_value = response(body)
        self.assertEqual(self.api.send("POST", "/graphql", {"query": "query {}"}), body)
