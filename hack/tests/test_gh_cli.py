import base64
import contextlib
from copy import deepcopy
import ctypes
import importlib.util
import io
import json
import os
from pathlib import Path
import pty
import select
import signal
import stat
import subprocess
import sys
import tempfile
import termios
import time
import unittest
from unittest.mock import Mock, patch


SPEC = importlib.util.spec_from_file_location(
    "gh_runtime", Path(__file__).resolve().parents[1] / "scripts" / "gh_runtime.py",
)
gh = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(gh)

MANIFEST = Path(".local/config/github/manifest.json")
CFG = gh.configuration("Example", "Work", "Test-Mac", {"develop": "11", "code-review": "12"})
OLD = gh.configuration("Example", "Old", "Test-Mac", {"develop": "31", "code-review": "32"})
KEYS = {"develop": b"synthetic-input-one", "code-review": b"synthetic-input-two"}
TOKEN = "ghs_synthetic-not-a-credential"
SETUP_ENV = {
    "GH_APPS_NONINTERACTIVE": "1",
    "GH_APPS_REPOSITORY": "https://github.com/example/work",
    "GH_APPS_WORKSTATION": "test-mac",
    "GH_APPS_DEVELOP_APP_ID": "11",
    "GH_APPS_CODE_REVIEW_APP_ID": "12",
    "GH_APPS_DEVELOP_PEM_PATH": "/somewhere/Dev Agent.pem",
    "GH_APPS_CODE_REVIEW_PEM_PATH": "/somewhere/Review Agent.pem ",
}


@contextlib.contextmanager
def temporary_cwd():
    cwd = os.getcwd()
    with tempfile.TemporaryDirectory() as directory:
        os.chdir(directory)
        try:
            yield Path(directory)
        finally:
            os.chdir(cwd)


def init_checkout(directory):
    subprocess.run(
        ["/usr/bin/git", "init", "-q", "--template="], cwd=directory, check=True,
        env={**gh.SAFE_ENV, "HOME": str(directory), "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"},
    )
    (directory / ".gitignore").write_text("/.local/\n", encoding="utf-8")
    with (directory / ".git/config").open("a") as config:
        config.write('[remote "origin"]\n\turl = https://github.com/example/work.git\n')


@contextlib.contextmanager
def checkout():
    with temporary_cwd() as directory, patch.dict(os.environ, {}, clear=True):
        init_checkout(directory)
        yield directory


class API:
    def __init__(self, role, log, changes=None):
        self.log = log
        self.role = role
        app_id = int(CFG["apps"][role]["app_id"])
        perms = gh.ROLES[role]
        self.responses = {
            "/app": {"id": app_id, "permissions": perms, "slug": role},
            "/repos/example/work/installation": {
                "id": 100 + app_id, "app_id": app_id, "account": {"login": "Example"},
                "repository_selection": "selected", "permissions": perms, "suspended_at": None,
            },
            "/apps/" + role: {"id": app_id},
            f"/app/installations/{100 + app_id}/access_tokens": {
                "permissions": perms, "token": TOKEN, "repository_selection": "selected",
            },
            "/installation/repositories?per_page=2": {
                "total_count": 1, "repositories": [
                    {"id": 20, "full_name": "Example/Work", "private": True, "visibility": "private"},
                ],
            },
        }
        for path, replacement in (changes or {}).items():
            self.responses[path] = replacement

    def call(self, step, method, path, credential, expected=200, payload=None):
        self.log.append((self.role, method, path, credential, expected, payload))
        value = self.responses[path]
        if isinstance(value, Exception):
            raise value
        return None if expected == 404 else deepcopy(value)


class TwoApps:
    def __init__(self):
        self.log = []
        self.apps = {role: API(role, self.log) for role in gh.ROLES}

    def personal(self, visibility="private"):
        for index, (role, app) in enumerate(self.apps.items()):
            owner = {"type": "User", "login": "Example", "id": 9}
            app.responses["/repos/example/work/installation"]["account"] = owner
            entry = app.responses["/installation/repositories?per_page=2"]["repositories"][0]
            entry.update(owner=owner, visibility=visibility, private=visibility == "private")
            app.responses[f"/users/{role}%5Bbot%5D"] = {
                "id": 41 + index, "type": "Bot", "login": role + "[bot]",
            }
        return self

    def call(self, step, method, path, credential, **kwargs):
        if path == "/app":
            self.current = self.apps[credential]
        return self.current.call(step, method, path, credential, **kwargs)


class FakeKeychain:
    def __init__(self, entries=None, fail_create=False):
        self.events = []
        self.entries = dict(entries or {})
        self.fail_create = fail_create

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def query(self, label):
        self.events.append(("query", label))
        return self.entries.get(label)

    def create(self, label, key):
        self.events.append(("create", label))
        if label in self.entries:
            return False
        if self.fail_create and "/code-review/" in label:
            raise gh.Failure("Синтетический отказ записи.")
        self.entries[label] = key
        return True


def label(role):
    return CFG["apps"][role]["credentials"]["macos_keychain"]["service"]


class APITests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {k: "" for k in (
            "HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "NO_PROXY", "no_proxy")})
        env.start()
        self.addCleanup(env.stop)

    def test_proxy_routes_and_tls_context(self):
        github = object.__new__(gh.GitHub)
        github.tls = object()
        os.environ.update(https_proxy="http://proxy.invalid:8080", HTTP_PROXY="http://fallback.invalid")
        for bypass, direct in (("github.com", True), (".github.com:443", True), ("*", True),
                               ("other.invalid,api.github.com", True), ("api.github.com:80", False),
                               ("hub.com", False), ("telegram.org", False)):
            with self.subTest(bypass=bypass), patch.object(gh.http.client, "HTTPSConnection") as factory:
                os.environ["no_proxy"] = bypass
                conn = factory.return_value
                conn.getresponse.return_value.status = 200
                conn.getresponse.return_value.read.return_value = b"{}"
                github.call("Проверка", "GET", "/app", TOKEN)
                if direct:
                    factory.assert_called_once_with("api.github.com", timeout=15, context=github.tls)
                    conn.set_tunnel.assert_not_called()
                else:
                    factory.assert_called_once_with("proxy.invalid", 8080, timeout=15, context=github.tls)
                    conn.set_tunnel.assert_called_once_with("api.github.com", 443)

    def verify(self, changes=None):
        log = []
        with patch.object(gh, "app_jwt", return_value="mock-jwt"):
            gh.verify_role(API("develop", log, changes), CFG, "develop", KEYS["develop"], audit=True)
        return log

    def test_routine_role_check_has_no_anonymous_probe(self):
        log = []
        with patch.object(gh, "app_jwt", return_value="mock-jwt"):
            gh.verify_role(API("develop", log), CFG, "develop", KEYS["develop"], audit=False)
        self.assertTrue(log)
        self.assertTrue(all(call[3] is not None for call in log))
        self.assertNotIn("/apps/develop", [call[2] for call in log if call[3] is None])

    def test_exact_requests_from_app_to_private_single_repo(self):
        self.assertEqual(self.verify(), [
            ("develop", "GET", "/app", "mock-jwt", 200, None),
            ("develop", "GET", "/repos/example/work/installation", "mock-jwt", 200, None),
            ("develop", "GET", "/apps/develop", None, 404, None),
            ("develop", "POST", "/app/installations/111/access_tokens", "mock-jwt", 201,
             {"repositories": ["work"], "permissions": gh.ROLES["develop"]}),
            ("develop", "GET", "/apps/develop", TOKEN, 200, None),
            ("develop", "GET", "/installation/repositories?per_page=2", TOKEN, 200, None),
        ])

    def test_bad_app_installation_token_or_repository_fails_closed(self):
        responses = API("develop", []).responses
        for path, bad_fields in [
            ("/app", {"id": 12}),
            ("/app", {"public": True}),
            ("/app", {"slug": "bad/path"}),
            ("/app", {"permissions": {**gh.ROLES["develop"], "administration": "write"}}),
            ("/repos/example/work/installation", {"app_id": 12}),
            ("/repos/example/work/installation", {"repository_selection": "all"}),
            ("/repos/example/work/installation", {"suspended_at": "yesterday"}),
            ("/repos/example/work/installation", {"account": {"login": "somebody-else"}}),
            ("/repos/example/work/installation", {"permissions": {}}),
            ("/app/installations/111/access_tokens", {"permissions": {}}),
            ("/app/installations/111/access_tokens", {"repository_selection": "all"}),
            ("/app/installations/111/access_tokens", {"token": "reject\r\nInjected: test"}),
            ("/apps/develop", {"id": 32}),
            ("/apps/develop", {"public": True}),
            ("/installation/repositories?per_page=2", {"total_count": 2}),
            ("/installation/repositories?per_page=2", {"repositories": [
                {"id": 20, "full_name": "Example/Work", "private": False},
            ]}),
            ("/installation/repositories?per_page=2", {"repositories": [
                {"id": 20, "full_name": "Example/Work", "private": True, "visibility": "internal"},
            ]}),
            ("/installation/repositories?per_page=2", {"repositories": [
                {"id": 20, "full_name": "Example/Other", "private": True},
            ]}),
        ]:
            with self.subTest(path=path, fields=bad_fields):
                with self.assertRaises(gh.Failure):
                    self.verify({path: {**responses[path], **bad_fields}})

    def test_privacy_lookup_failure_is_not_accepted(self):
        with self.assertRaises(gh.Failure):
            self.verify({"/apps/develop": gh.Failure("Неожиданный HTTP 200.")})

    def test_both_apps_must_see_the_same_repository_id(self):
        for same in (True, False):
            api = TwoApps()
            if not same:
                scope = api.apps["code-review"].responses["/installation/repositories?per_page=2"]
                scope["repositories"][0]["id"] = 21
            with (
                self.subTest(same=same),
                patch.object(gh, "app_jwt", side_effect=list(gh.ROLES)) as jwt,
            ):
                if same:
                    gh.verify_both(api, CFG, KEYS)
                else:
                    with self.assertRaisesRegex(gh.Failure, "code-review"):
                        gh.verify_both(api, CFG, KEYS)
                self.assertEqual([c.args for c in jwt.call_args_list], [(11, KEYS["develop"]), (12, KEYS["code-review"])])

    def test_installation_http_error_names_only_the_target_repository(self):
        github = object.__new__(gh.GitHub)
        github.tls = object()
        with (
            patch.object(gh, "app_jwt", return_value=TOKEN),
            patch.object(gh.http.client, "HTTPSConnection") as factory,
        ):
            response = factory.return_value.getresponse.return_value
            response.status = 200
            app = API("develop", []).responses["/app"]

            def app_then_not_found(_limit):
                response.status = 404
                return json.dumps(app).encode()

            response.read.side_effect = app_then_not_found
            with self.assertRaisesRegex(gh.Failure, r"Установка для example/work: .*HTTP 404") as error:
                gh.verify_role(github, CFG, "develop", KEYS["develop"])
            self.assertNotIn(TOKEN, str(error.exception))
            response.read.assert_called_once()

    def test_transport_refuses_redirect_and_does_not_read_error_body(self):
        github = object.__new__(gh.GitHub)
        github.tls = object()
        with patch.object(gh.http.client, "HTTPSConnection") as factory:
            connection = factory.return_value
            response = connection.getresponse.return_value
            response.status = 302
            response.getheader.return_value = "https://different.invalid/"
            response.read.return_value = TOKEN.encode()
            with self.assertRaisesRegex(gh.Failure, r"HTTP 302") as failure:
                github.call("Проверка", "GET", "/app", TOKEN)
            self.assertNotIn(TOKEN, str(failure.exception))
            factory.assert_called_once_with("api.github.com", timeout=15, context=github.tls)
            connection.request.assert_called_once()
            response.read.assert_not_called()
            connection.close.assert_called_once()

    def test_rate_limit_headers_without_body_or_retry(self):
        github = object.__new__(gh.GitHub)
        github.tls = object()
        empty = {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1797694521"}
        cases = [
            (403, empty, "2026-12-19 15:35:21 UTC"),
            (403, {"Retry-After": "45"}, "45 с."),
            (429, {**empty, "Retry-After": "15"}, "15 с."),
            (429, {"Retry-After": TOKEN}, "лимит"),
            (403, {**empty, "X-RateLimit-Reset": TOKEN}, "лимит"),
            (403, {"X-RateLimit-Remaining": "5", "X-RateLimit-Reset": "1797694521"}, None),
            (403, {"Retry-After": TOKEN}, None),
        ]
        for status, headers, hint in cases:
            with self.subTest(status=status, hint=hint), patch.object(gh.http.client, "HTTPSConnection") as factory:
                conn = factory.return_value
                response = conn.getresponse.return_value
                response.status = status
                response.getheader.side_effect = headers.get
                with self.assertRaises(gh.Failure) as raised:
                    github.call("Проверка", "POST", "/test", TOKEN)
                message = str(raised.exception)
                self.assertIn(f"HTTP {status}", message)
                self.assertNotIn(TOKEN, message)
                if hint:
                    self.assertIsInstance(raised.exception, gh.RateLimited)
                    self.assertIn(hint, message)
                else:
                    self.assertNotIn("лимит", message)
                conn.request.assert_called_once()
                response.read.assert_not_called()

    def test_rate_limit_preserves_class_deadline_and_5xx_stays_temporary(self):
        with patch.object(gh.time, "time", return_value=1000):
            cases = [
                (403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1700"},
                 gh.RateLimited, 1700),
                (429, {"Retry-After": "120"}, gh.RateLimited, 1120),
                (429, {"Retry-After": "Thu, 01 Jan 1970 00:30:00 GMT"}, gh.RateLimited, 1800),
                (403, {"Retry-After": "120", "X-RateLimit-Remaining": "0",
                       "X-RateLimit-Reset": "2000"}, gh.RateLimited, 2000),
                (403, {"X-RateLimit-Remaining": "5"}, gh.Failure, None),
                (403, {"X-RateLimit-Remaining": "5", "Retry-After": "30"}, gh.RateLimited, 1030),
                (500, {}, gh.TemporaryFailure, 0),
                (503, {"Retry-After": "60"}, gh.TemporaryFailure, 1060),
            ]
            for status, headers, expected, deadline in cases:
                with self.subTest(status=status, headers=headers), \
                        patch.object(gh.http.client, "HTTPSConnection") as factory:
                    response = factory.return_value.getresponse.return_value
                    response.status = status
                    response.getheader.side_effect = headers.get
                    with self.assertRaises(gh.Failure) as raised:
                        github = object.__new__(gh.GitHub)
                        github.tls = object()
                        github.call("Проверка", "GET", "/apps/develop", None, expected=404)
                    self.assertIs(type(raised.exception), expected)
                    self.assertEqual(getattr(raised.exception, "until", None), deadline)
                    if expected is not gh.RateLimited:
                        self.assertNotIsInstance(raised.exception, gh.RateLimited)

    def test_duplicate_api_keys_rejected_without_response_dump(self):
        github = object.__new__(gh.GitHub)
        github.tls = object()
        with patch.object(gh.http.client, "HTTPSConnection") as factory:
            response = factory.return_value.getresponse.return_value
            response.status = 200
            response.read.return_value = f'{{"token":"{TOKEN}","token":"duplicate"}}'.encode()
            with self.assertRaises(gh.Failure) as failure:
                github.call("Проверка", "GET", "/app", TOKEN)
            self.assertNotIn(TOKEN, str(failure.exception))

    def test_tls_uses_builtin_trust_paths_without_key_logging(self):
        paths = gh.ssl.get_default_verify_paths()
        if not (os.path.exists(paths.openssl_cafile or "") or os.path.exists(paths.openssl_capath or "")):
            self.skipTest("в Python нет штатного пути к CA")
        with patch.dict(os.environ, {
            "HTTPS_PROXY": "http://proxy.invalid:9",
            "SSLKEYLOGFILE": "must-not-exist",
            "SSL_CERT_FILE": "/nonexistent/ca.pem",
            "SSL_CERT_DIR": "/nonexistent/ca-dir",
        }):
            with temporary_cwd():
                github = gh.GitHub()
                # Системный Python macOS с LibreSSL не поддерживает журнал ключей.
                if hasattr(gh.ssl.SSLContext, "keylog_filename"):
                    self.assertIsNone(github.tls.keylog_filename)
                self.assertTrue(github.tls.check_hostname)
                self.assertEqual(github.tls.verify_mode, gh.ssl.CERT_REQUIRED)
                self.assertEqual(list(Path(".").iterdir()), [])


class AgentRoutingTests(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.record = {"repo": "example/work", "repo_id": 20, "owner_id": 9,
                       "bots": {}, "app_ids": {"code-review": "12"}}
        import agent_workflows
        self.agent = agent_workflows
        stack.enter_context(patch.object(self.agent, "gh_runtime", gh))
        self.handler = stack.enter_context(patch.object(self.agent, "run", return_value={"ok": True}))
        stack.enter_context(patch.object(gh.resource, "setrlimit"))
        stack.enter_context(patch.object(gh, "current", return_value=CFG))
        stack.enter_context(patch.object(gh, "binding", return_value=self.record))
        self.keys = FakeKeychain({label("develop"): KEYS["develop"]})
        self.keychain = stack.enter_context(patch.object(gh, "Keychain", return_value=self.keys))
        self.github = stack.enter_context(patch.object(gh, "GitHub"))
        self.verify = stack.enter_context(patch.object(gh, "verify_role", return_value=(20, 9, {}, TOKEN)))

    def invoke(self, args, platform="darwin", expected=0):
        with (patch.object(sys, "platform", platform),
              contextlib.redirect_stdout(io.StringIO()) as output,
              contextlib.redirect_stderr(io.StringIO()) as errors):
            self.assertEqual(self.agent.main(args), expected, errors.getvalue())
        if expected:
            self.assertEqual(output.getvalue(), "")
            return errors.getvalue()
        self.assertEqual(json.loads(output.getvalue()), {"ok": True})
        api, command, payload = self.handler.call_args.args
        self.assertEqual((api.repo_id, command, payload["repo_id"]), (20, args[0], 20))
        return api

    def test_preview_and_run_verify_only_develop(self):
        for command in ("select-issue", "implement-issue", "verify-checkouts"):
            with self.subTest(command=command):
                api = self.invoke([command, "20"])
                self.assertEqual(self.keys.events, [("query", label("develop"))])
                self.keys.events.clear()
                self.verify.assert_called_once_with(
                    self.github.return_value, CFG, "develop", KEYS["develop"], target=self.record,
                    merge=False, workflows=False, review=False, audit=False, facts={},
                )
                self.verify.reset_mock()
                self.assertIs(api._client, self.github.return_value)
                self.assertEqual(api.token, TOKEN)

    def test_local_modes_need_neither_keychain_nor_github(self):
        for args in (["attempt-status", "20"], ["acknowledge-attempt", "20", "a" * 32, "confirm"]):
            api = self.invoke(args, platform="linux")
            self.assertIsNone(api._client)
            self.assertIsNone(api.token)
        self.keychain.assert_not_called()
        self.github.assert_not_called()
        self.verify.assert_not_called()

    def test_invalid_input_stops_before_keychain(self):
        for args in ([], ["run", "20"], ["implement-issue", "21"], ["implement-issue", "020"],
                     ["select-issue", "20", "workflows", "confirm"], ["acknowledge-attempt", "20"],
                     ["acknowledge-attempt", "20", "a" * 32, "yes"]):
            self.invoke(args, expected=1)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(gh.main(["dispatch"]), 2)
        self.keychain.assert_not_called()
        self.github.assert_not_called()
        self.handler.assert_not_called()


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(checkout())
        self.apps = TwoApps().personal()
        self.keys = FakeKeychain()
        stack.enter_context(patch.object(gh, "Keychain", return_value=self.keys))
        stack.enter_context(patch.object(gh, "GitHub", return_value=self.apps))
        stack.enter_context(patch.object(gh, "read_pem", side_effect=lambda path: KEYS[
            "develop" if "Dev" in path else "code-review"]))
        stack.enter_context(patch.object(gh, "app_jwt", side_effect=lambda aid, _: "develop" if aid == 11 else "code-review"))
        stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
        stack.enter_context(patch.object(gh.resource, "setrlimit"))

    def enroll(self, visibility="private"):
        with patch.dict(os.environ, {**SETUP_ENV, "GH_APPS_CONFIRM_ID": "20",
                                     "GH_APPS_CONFIRM_VISIBILITY": visibility}):
            gh.connect_apps()
        self.keys.events.clear()
        return json.loads(MANIFEST.read_text())["context"]["workflow"]

    def invoke(self, command, raw=b"{}"):
        with (patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(raw))),
              contextlib.redirect_stdout(io.StringIO()) as output):
            gh.workflow(command)
        return json.loads(output.getvalue())

    def replace_approvers(self, entries):
        data = {"repo_id": 20, "confirmed": True, "approvers": entries}
        return self.invoke("approvers", json.dumps(data).encode())

    def test_approvers_read_replace_clear_and_route_only_root_policy(self):
        self.enroll()
        cfg = json.loads(MANIFEST.read_text())
        entry = {"github_id": "77", "permissions": ["approve-development"]}
        cfg["context"]["approvers"] = [entry]
        cfg["apps"]["develop"]["credentials"]["future"] = {"key": "ref"}
        MANIFEST.write_text(json.dumps(cfg))
        empty = {"repo_id": 20, "owner_id": 9, "approvers": []}
        self.apps.log.clear()
        handler = Mock()
        handler.run.return_value = {}
        with patch.dict(sys.modules, gh_git=handler):
            self.assertEqual(self.invoke("approvers"), empty)
            self.invoke("commit")
            self.assertEqual(handler.run.call_args.args[0].approvers, [])
            self.assertFalse(self.keys.events or self.apps.log)
            entries = [entry, {"github_id": "78", "permissions": ["resume-development"]}]
            self.assertEqual(self.replace_approvers(entries), {**empty, "approvers": entries})
            self.assertEqual(self.keys.events, [("query", label(role)) for role in gh.ROLES])
            self.assertEqual([role for role, method, *_ in self.apps.log if method == "POST"], list(gh.ROLES))
            self.invoke("commit")
            self.assertEqual(handler.run.call_args.args[0].approvers, entries)
            self.assertEqual(self.replace_approvers([]), empty)
            self.assertEqual(json.loads(MANIFEST.read_text()), {**cfg, "approvers": []})

    def test_approvers_invalid_input_and_manifest_fail_closed(self):
        self.enroll()
        before = MANIFEST.read_bytes()
        entry = {"github_id": "77", "permissions": ["approve-development"]}
        invalid = [None, {}, [None], [entry, entry], [{**entry, "name": "other"}], [{}]]
        invalid.extend([{**entry, "github_id": value}] for value in (
            True, 0, -1, 1.0, 77, "0", "077", "-1", " 77", "9", "41", "42", str(2**63)))
        invalid.extend([{**entry, "permissions": value}] for value in (
            [], "approve-development", ["other"], [None], [{}], ["resume-development"] * 2))
        for entries in invalid:
            with self.subTest(entries=entries):
                with self.assertRaises(gh.Failure):
                    self.replace_approvers(entries)
                self.assertEqual(MANIFEST.read_bytes(), before)
                MANIFEST.write_text(json.dumps({**json.loads(before), "approvers": entries}))
                with self.assertRaises(gh.Failure):
                    self.invoke("approvers")
                MANIFEST.write_bytes(before)
        data = {"repo_id": 20, "confirmed": True, "approvers": []}
        for override in ({"repo_id": 21}, {"repo_id": 20.0}, {"confirmed": 1}, {"confirmed": False}, {"extra": 1}):
            with self.assertRaises(gh.Failure):
                self.invoke("approvers", json.dumps({**data, **override}).encode())
        for key in data:
            with self.assertRaises(gh.Failure):
                self.invoke("approvers", json.dumps({k: v for k, v in data.items() if k != key}).encode())
        with self.assertRaises(gh.Failure):
            self.invoke("queue", b'{"approvers":[]}')
        self.assertFalse(self.keys.events)
        self.assertEqual(MANIFEST.read_bytes(), before)

    def test_approvers_lock_second_role_and_manifest_race(self):
        self.enroll()
        before = MANIFEST.read_bytes()
        with gh.Store("github").locked(), self.assertRaises(gh.Failure):
            self.replace_approvers([])
        self.assertFalse(self.keys.events)
        app = self.apps.apps["code-review"].responses["/app"]
        with patch.dict(app, id=13), self.assertRaisesRegex(gh.Failure, "code-review"):
            self.replace_approvers([])
        self.assertEqual(MANIFEST.read_bytes(), before)
        with patch.object(gh, "verify_current", side_effect=lambda _: MANIFEST.write_bytes(before + b" ")):
            with self.assertRaises(gh.Failure):
                self.replace_approvers([])
        self.assertEqual(MANIFEST.read_bytes(), before + b" ")

    def test_approvers_preserved_only_for_same_binding(self):
        self.enroll()
        entries = [{"github_id": "77", "permissions": ["approve-development", "resume-development"]}]
        self.replace_approvers(entries)
        self.enroll()
        self.assertEqual(self.invoke("approvers")["approvers"], entries)
        self.apps.personal("public")
        self.enroll("public")
        self.assertNotIn("approvers", json.loads(MANIFEST.read_text()))

    def test_recover_dispatch_from_trusted_cli_in_untrusted_checkout(self):
        self.enroll()
        state = dict(status="pending", repo_id=20, issue=7, attempt="a" * 32,
                     snapshot="b" * 64, base_sha="c" * 40)
        store = gh.Store("github-dispatch")
        with store.locked() as lock, store.stage(state, None, lock) as staged:
            staged.install()
        Path("hack/scripts").mkdir(parents=True)
        Path("hack/scripts/agent-cli.sh").write_text("exit 99\n")
        Path("hack/scripts/agent_workflows.py").write_text("raise SystemExit(99)\n")
        Path("Taskfile.yml").write_text("invalid\n")
        with tempfile.TemporaryDirectory() as trusted:
            scripts = Path(trusted) / "scripts"
            scripts.mkdir()
            source = Path(gh.__file__).parent
            for name in ("agent-cli.sh", "python-cli.sh", "agent-cli.py", "agent_workflows.py",
                         "gh_runtime.py", "gh_api.py", "gh_approvers.py", "gh_budget.py",
                         "gh_budget_core.py", "gh_audit.py", "gh_issues.py", "gh_pr.py",
                         "gh_history.py", "local_config.py", "http_transport.py",
                         "scheduling.py", "spec_agent.py"):
                (scripts / name).write_bytes((source / name).read_bytes())

            def invoke(command, *args):
                result = subprocess.run(
                    ["/bin/sh", str(scripts / "agent-cli.sh"), command, str(Path.cwd()), "20", *args],
                    env={"PATH": "/usr/bin:/bin", "HOME": trusted}, timeout=30,
                    capture_output=True, text=True,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                return json.loads(result.stdout)

            self.assertEqual(invoke("attempt-status"), state)
            reply = invoke("acknowledge-attempt", state["attempt"], "confirm")
            self.assertEqual(reply["status"], "acknowledged")
            self.assertEqual(invoke("attempt-status")["status"], "idle")
            self.assertEqual(store.snapshot()[0], {"status": "idle", "repo_id": 20})
            self.assertFalse((Path(trusted) / ".local").exists())

    def test_confirmation_is_a_pair_and_not_a_replacement_for_verification(self):
        for env in ({"GH_APPS_CONFIRM_ID": "20"}, {"GH_APPS_CONFIRM_VISIBILITY": "private"},
                    {"GH_APPS_CONFIRM_ID": "0", "GH_APPS_CONFIRM_VISIBILITY": "private"},
                    {"GH_APPS_CONFIRM_ID": "20", "GH_APPS_CONFIRM_VISIBILITY": "internal"}):
            with self.subTest(env=env), self.assertRaises(gh.Failure):
                gh.setup_from_env({**SETUP_ENV, **env})
        self.assertIsNone(gh.setup_from_env({"GH_APPS_CONFIRM_ID": "20", "GH_APPS_CONFIRM_VISIBILITY": "public"}))
        with self.assertRaises(gh.Failure):
            self.enroll("public")
        self.apps.personal("public")
        with patch.dict(os.environ, SETUP_ENV), self.assertRaises(gh.Failure):
            gh.connect_apps()
        self.assertFalse(self.keys.entries)
        self.assertFalse(MANIFEST.exists())
        record = self.enroll("public")
        self.assertEqual(gh.status(), record)
        self.assertEqual(record["repo_id"], 20)
        self.assertEqual(record["visibility"], "public")
        self.assertNotIn(TOKEN, MANIFEST.read_text())
        self.apps.personal()
        with self.assertRaises(gh.Failure):
            gh.status()
        self.assertEqual(self.enroll()["visibility"], "private")

    def test_legacy_status_only_and_changed_origin_before_keychain(self):
        with patch.dict(os.environ, SETUP_ENV):
            gh.connect_apps()
        self.assertIsNone(gh.status())
        for command in gh.WORKFLOW:
            with self.assertRaises(gh.Failure):
                self.invoke(command)
        self.enroll()
        config = Path(".git/config")
        text = config.read_text()
        for changed in (text.replace("work.git", "other.git"),
                        text.replace("https://github.com/", "git@github.com:"),
                        text + "\tpushurl = https://github.com/example/else\n",
                        text + "\turl = https://github.com/example/work.git\n",
                        text + '[url "https://example.invalid/"]\n\tinsteadOf = https://github.com/\n'):
            config.write_text(changed)
            for command in ("commit", "push"):
                with self.assertRaisesRegex(gh.Failure, "origin"):
                    self.invoke(command)
        self.assertFalse(self.keys.events)

    def test_drift_stops_before_dispatch(self):
        self.enroll()
        responses = self.apps.apps["develop"].responses
        entry = responses["/installation/repositories?per_page=2"]["repositories"][0]
        bot = responses["/users/develop%5Bbot%5D"]
        with patch.dict(sys.modules, gh_issues=Mock()) as modules:
            for target, change in ((responses["/app"], {"public": True}),
                                   (responses["/apps/develop"], {"public": True}),
                                   (responses["/apps/develop"], {"public": None}),
                                   (entry, {"id": 21}), (entry, {"private": False, "visibility": "public"}),
                                   (entry["owner"], {"id": 10}), (entry["owner"], {"type": "Organization"}),
                                   (bot, {"id": True}), (bot, {"id": 43}), (bot, {"type": "User"}),
                                   (bot, {"login": "other[bot]"})):
                with self.subTest(change=change), patch.dict(target, change), self.assertRaises(gh.Failure):
                    self.invoke("queue")
            modules["gh_issues"].run.assert_not_called()

    def test_duplicate_bot_or_unexpected_permission_blocks_enrollment(self):
        responses = self.apps.apps["code-review"].responses
        with patch.dict(responses["/users/code-review%5Bbot%5D"], id=41), self.assertRaises(gh.Failure):
            self.enroll()
        for role, extra in (("code-review", gh.MERGE_READ), ("develop", {"statuses": "write"}),
                            ("code-review", {"workflows": "write"}), ("develop", {"workflows": "read"}),
                            ("develop", {"commit_statuses": "read"})):
            app = self.apps.apps[role].responses["/app"]
            with patch.dict(app, permissions={**gh.ROLES[role], **extra}), self.assertRaises(gh.Failure):
                self.enroll()
        self.assertFalse(self.keys.entries)

    def test_workflows_only_for_explicit_develop_push_and_merge(self):
        app = self.apps.apps["develop"].responses
        base = gh.ROLES["develop"].copy()
        full = {**base, **gh.MERGE_READ, "workflows": "write"}
        for path in ("/app", "/repos/example/work/installation"):
            app[path]["permissions"] = full
        self.assertEqual(self.enroll(), gh.status())
        for name in ("push", "merge"):
            normal = {**base, **(gh.MERGE_READ if name == "merge" else {})}
            for data in ({}, {"workflows": False}, {"workflows": True}):
                requested = {**normal, **({"workflows": "write"} if data.get("workflows") else {})}
                app["/app/installations/111/access_tokens"]["permissions"] = requested
                handler = Mock()
                handler.run.return_value = {"ok": True}
                self.apps.log.clear()
                with self.subTest(name=name, data=data), patch.dict(sys.modules, gh_git=handler, gh_pr=handler):
                    self.assertEqual(self.invoke(name, json.dumps(data).encode()), {"ok": True})
                    self.assertEqual(self.apps.log[2][-1], {"permissions": requested, "repository_ids": [20]})
                    handler.run.assert_called_once()
        self.assertEqual(gh.ROLES["develop"], base)

    def test_workflows_refuses_missing_or_mismatched_grants(self):
        self.enroll()
        app = self.apps.apps["develop"].responses
        base = gh.ROLES["develop"]
        extra = {**base, "workflows": "write"}
        handler = Mock()
        with patch.dict(sys.modules, gh_git=handler):
            for path in ("/app", "/repos/example/work/installation", "/app/installations/111/access_tokens"):
                with self.subTest(missing=path), self.assertRaises(gh.Failure):
                    self.invoke("push", b'{"workflows":true}')
                app[path]["permissions"] = extra
            with self.assertRaises(gh.Failure):
                self.invoke("push")
            handler.run.assert_not_called()

    def test_invalid_workflows_flag_stops_before_access(self):
        for name in gh.WORKFLOW:
            values = [1, "true", None] if name in ("push", "merge") else [True, False]
            for value in values:
                with self.subTest(name=name, value=value), self.assertRaisesRegex(gh.Failure, "workflows"):
                    self.invoke(name, json.dumps({"workflows": value}).encode())
        self.assertFalse(self.keys.events or self.apps.log)

    def test_review_requires_matching_grants_and_app_identity(self):
        self.enroll()
        app = self.apps.apps["code-review"].responses
        full = {**gh.ROLES["code-review"], "checks": "write"}
        installation = "/repos/example/work/installation"
        minted = "/app/installations/112/access_tokens"
        with patch.dict(sys.modules, gh_pr=Mock()) as modules:
            for path in ("/app", installation, minted):
                with self.subTest(missing=path), self.assertRaises(gh.Failure):
                    self.invoke("review")
                app[path]["permissions"] = full
            with self.assertRaises(gh.Failure):
                gh.status()
            for path, field in (("/app", "id"), (installation, "app_id"), ("/apps/code-review", "id")):
                with self.subTest(path=path), patch.dict(app[path], {field: 42}), self.assertRaises(gh.Failure):
                    self.invoke("review")
            for path in ("/app", installation, minted):
                app[path]["permissions"] = {**full, "contents": "write"}
            with self.assertRaises(gh.Failure):
                self.invoke("review")
            modules["gh_pr"].run.assert_not_called()

    def test_single_role_dispatch_and_permissions(self):
        reviewer = self.apps.apps["code-review"].responses
        base = {"metadata": "read", "contents": "read", "pull_requests": "write"}
        publish = {**base, "checks": "write"}
        for key in ("/app", "/repos/example/work/installation"):
            reviewer[key]["permissions"] = publish
        self.assertEqual(self.enroll(), gh.status())
        self.assertEqual([path for _, _, path, auth, _, _ in self.apps.log if auth is None],
                         ["/apps/develop", "/apps/code-review"])
        self.assertEqual([payload["permissions"] for role, method, *_, payload in self.apps.log
                          if role == "code-review" and method == "POST"], [base, base])
        reviewer["/app/installations/112/access_tokens"]["permissions"] = publish
        app = self.apps.apps["develop"].responses
        with patch.dict(sys.modules, gh_pr=Mock()), self.assertRaises(gh.Failure):
            self.invoke("merge")
        extended = {**gh.ROLES["develop"], **gh.MERGE_READ}
        for key in ("/app", "/repos/example/work/installation"):
            app[key]["permissions"] = extended
        routes = {"gh_issues": ("queue", "issue", "create-issue", "assign", "pause", "resume"),
                  "gh_git": ("commit", "push"), "gh_pr": ("pr", "request-review", "review", "merge")}
        for module, commands in routes.items():
            handler = Mock()
            handler.run.return_value = {"ok": True}
            for name in commands:
                self.keys.events.clear()
                self.apps.log.clear()
                if name == "merge":
                    app["/app/installations/111/access_tokens"]["permissions"] = extended
                with self.subTest(name=name), patch.dict(sys.modules, {module: handler}):
                    self.assertEqual(self.invoke(name, b'{"n":1}'), {"ok": True})
                    api, command, data = handler.run.call_args.args
                    self.assertEqual((command, data), (name, {"n": 1}))
                    self.assertEqual((api.repo, api.repo_id, api.owner_id), ("example/work", 20, 9))
                    self.assertEqual(api.bots["develop"], {"id": 41, "login": "develop[bot]"})
                    self.assertEqual(api.review_app_id, 12)
                    if name == "commit":
                        self.assertIsNone(api.token)
                        self.assertFalse(self.keys.events or self.apps.log)
                        continue
                    role = "code-review" if name == "review" else "develop"
                    self.assertEqual(self.keys.events, [("query", label(role))])
                    self.assertEqual(api.token, TOKEN)
                    expected = {"merge": extended, "review": publish}.get(name, gh.ROLES[role])
                    self.assertTrue(all(call[3] for call in self.apps.log))
                    self.assertEqual(self.apps.log[2][-1], {"permissions": expected, "repository_ids": [20]})
                    self.assertEqual(self.apps.log[3][2:5], (f"/apps/{role}", TOKEN, 200))
        with self.assertRaises(gh.Failure):
            self.invoke("queue")  # Токен сохранил лишние права merge.
        app["/app/installations/111/access_tokens"]["permissions"] = gh.ROLES["develop"]
        reviewer["/app/installations/112/access_tokens"]["permissions"] = gh.ROLES["code-review"]
        self.keys.events.clear()
        self.apps.log.clear()
        with patch.dict(sys.modules, gh_pr=handler):
            self.invoke("issue-resolve-thread", b'{}')
        self.assertEqual(self.keys.events, [("query", label("develop"))])
        self.assertEqual(handler.run.call_args.args[0].repo_id, 20)
        self.assertEqual([entry[-1]["permissions"] for entry in self.apps.log if entry[1] == "POST"],
                         [gh.ROLES["develop"]])

    def test_strict_input_before_storage(self):
        for raw in (b"", b"[]", b"{}{}", b'{"x":{"n":1,"n":2}}', b'{"x":NaN}', b'{"x":1e999}',
                    b'{"x":"\\udfff"}', b'{"x":"\xff"}', b"{}" + b" " * 1048576):
            with self.assertRaisesRegex(gh.Failure, "JSON"):
                self.invoke("queue", raw)

    def test_dispatch_with_real_queue_module_and_synthetic_transport(self):
        self.enroll()
        original = self.apps.call

        def call(step, method, path, credential, **kwargs):
            if path == "/repos/example/work/issues?state=open":
                self.assertTrue(kwargs["page"])
                self.assertEqual(credential, TOKEN)
                return [{"state": "open", "number": 1}, {"state": "open", "pull_request": {}}], None
            return original(step, method, path, credential, **kwargs)

        cli_sys = Mock(platform="darwin", stdin=io.TextIOWrapper(io.BytesIO(b"{}")), stderr=sys.stderr)
        with (patch.object(self.apps, "call", side_effect=call), patch.object(gh, "sys", cli_sys),
              contextlib.redirect_stdout(io.StringIO()) as output):
            self.assertEqual(gh.main(["queue", "{}"]), 2)
            self.assertEqual(gh.main(["queue"]), 0)
            self.assertEqual(json.loads(output.getvalue()), [{"state": "open", "number": 1}])

    def test_token_never_echoed_by_dispatch(self):
        self.enroll()
        handler = Mock()
        with patch.dict(sys.modules, gh_issues=handler):
            handler.run.return_value = {"unsafe": TOKEN}
            with self.assertRaises(gh.Failure) as error:
                self.invoke("queue")
            self.assertNotIn(TOKEN, str(error.exception))
            handler.run.side_effect = gh.Failure(TOKEN)
            with self.assertRaises(gh.Failure) as error:
                self.invoke("queue")
            self.assertNotIn(TOKEN, str(error.exception))

    def audit_path(self):
        return Path(".local/config/github-audit/manifest.json")

    def quota_path(self):
        return Path(".local/config/github-quota/manifest.json")

    def current_binding(self):
        cfg = gh.current()
        return cfg, gh.binding(cfg)

    def test_audit_confirmation_and_routine_status_without_anonymous_probe(self):
        start = 1_800_000_000
        with patch.object(gh.time, "time", return_value=start):
            record = self.enroll()
        path = self.audit_path()
        data = json.loads(path.read_text())
        self.assertEqual(data["state"], "confirmed")
        self.assertEqual(data["checked_at"], start)
        self.assertEqual(data["refresh_at"], start + 43200)
        self.assertEqual(data["expires_at"], start + 86400)
        self.assertEqual(set(data["apps"]), set(gh.ROLES))
        self.assertNotIn(TOKEN, path.read_text())
        self.assertNotIn("synthetic", path.read_text())
        self.apps.log.clear()
        with patch.object(gh.time, "time", return_value=start + 100):
            self.assertEqual(gh.status(), record)
        self.assertTrue(self.apps.log)
        self.assertTrue(all(call[3] is not None for call in self.apps.log))
        self.apps.log.clear()
        with patch.object(gh.time, "time", return_value=start + 101):
            self.assertEqual(gh.audit_apps(), record)
        self.assertEqual([call[2] for call in self.apps.log if call[3] is None],
                         ["/apps/develop", "/apps/code-review"])
        self.assertEqual(json.loads(path.read_text())["checked_at"], start + 101)

    def test_refresh_uses_existing_automation_and_temporary_failure_keeps_confirmation(self):
        start = 1_800_000_000
        with patch.object(gh.time, "time", return_value=start):
            self.enroll()
        cfg, record = self.current_binding()
        self.apps.log.clear()
        with patch.object(gh.time, "time", return_value=start + 43200 - 1):
            gh.ensure_audit_refresh(cfg, record)
        self.assertFalse(self.apps.log)
        until = start + 43200 + 1800
        original = self.apps.call

        def fail_second_role(step, method, path, credential, **kwargs):
            if path == "/apps/code-review" and credential is None:
                raise gh.RateLimited("лимит", until)
            return original(step, method, path, credential, **kwargs)

        with patch.object(self.apps, "call", side_effect=fail_second_role):
            with patch.object(gh.time, "time", return_value=start + 43200):
                gh.ensure_audit_refresh(cfg, record)
            self.assertEqual(json.loads(self.audit_path().read_text())["checked_at"], start)
            self.assertEqual(self.quota_path().exists(), True)
            self.apps.log.clear()
            with patch.object(gh.time, "time", return_value=start + 43200 + 100):
                self.assertEqual(gh.status(), record)
            self.assertTrue(self.apps.log)
            self.assertTrue(all(call[3] is not None for call in self.apps.log))
            self.apps.log.clear()
            with patch.object(gh.time, "time", return_value=start + 43200 + 101):
                with self.assertRaises(gh.RateLimited) as error:
                    gh.audit_apps()
            self.assertEqual(error.exception.until, until)
            self.assertEqual(error.exception.role, "code-review")
            self.assertIn("code-review", str(error.exception))
            self.assertIn("UTC", str(error.exception))
            self.assertFalse(self.apps.log)
        with patch.object(gh.time, "time", return_value=until):
            gh.audit_apps()
        self.assertEqual(json.loads(self.audit_path().read_text())["checked_at"], until)
        self.assertFalse(json.loads(self.quota_path().read_text())["scopes"])

    def test_role_error_type_deadline_and_restart_before_deadline(self):
        start = 1_800_000_000
        with patch.object(gh.time, "time", return_value=start):
            self.enroll()
        original = self.apps.call
        for index, role in enumerate(("code-review", "develop"), 1):
            until = start + 10000 * index
            now = until - 5000

            def fail(step, method, path, credential, role=role, until=until, **kwargs):
                if path == f"/apps/{role}" and credential is None:
                    raise gh.RateLimited("лимит", until)
                return original(step, method, path, credential, **kwargs)

            self.apps.log.clear()
            with patch.object(self.apps, "call", side_effect=fail), \
                    patch.object(gh.time, "time", return_value=now):
                with self.assertRaises(gh.RateLimited) as error:
                    gh.audit_apps()
            self.assertEqual(error.exception.until, until)
            self.assertEqual(error.exception.role, role)
            self.assertTrue(str(error.exception).startswith(role + ": "))
            self.apps.log.clear()
            with patch.object(gh.time, "time", return_value=now + 1):
                with self.assertRaises(gh.RateLimited) as repeated:
                    gh.audit_apps()
            self.assertEqual(repeated.exception.until, until)
            self.assertEqual(repeated.exception.role, role)
            self.assertIn("UTC", str(repeated.exception))
            self.assertFalse(self.apps.log)

    def test_audit_expiry_clock_rollback_and_write_gating(self):
        start = 1_800_000_000
        with patch.object(gh.time, "time", return_value=start):
            self.enroll()
        cfg, record = self.current_binding()
        with patch.object(gh.time, "time", return_value=start + 86400):
            with self.assertRaisesRegex(gh.Failure, "истёк"):
                gh.status()
        self.assertEqual(json.loads(self.audit_path().read_text())["observed_at"], start + 86400)
        with patch.object(gh.time, "time", return_value=start + 3600):
            with self.assertRaisesRegex(gh.Failure, "откатились"):
                gh.status()
            with self.assertRaisesRegex(gh.Failure, "откатились"):
                gh.ensure_audit_refresh(cfg, record)
        handler = Mock()
        handler.run.return_value = {"ok": True}
        with patch.object(gh.time, "time", return_value=start + 86401):
            with patch.dict(sys.modules, gh_issues=handler):
                with self.assertRaisesRegex(gh.Failure, "истёк"):
                    self.invoke("assign", b'{"n":1}')
                handler.run.assert_not_called()
                self.assertEqual(self.invoke("queue"), {"ok": True})
            gh.audit_apps()
        self.assertEqual(json.loads(self.audit_path().read_text())["checked_at"], start + 86401)
        with patch.object(gh.time, "time", return_value=start + 86402):
            self.assertEqual(gh.status(), record)

    def test_audit_refresh_reads_time_after_network_requests(self):
        start = 1_800_000_000
        with patch.object(gh.time, "time", return_value=start):
            self.enroll()
        cfg, record = self.current_binding()
        clock = {"now": start + 43200}
        quota = gh.gh_budget.Budget()
        with patch.object(gh.time, "time", side_effect=lambda: clock["now"]):
            quota.reserve("anonymous:api.github.com")
        original = self.apps.call
        advanced = {"done": False}

        def call(step, method, path, credential, **kwargs):
            result = original(step, method, path, credential, **kwargs)
            if not advanced["done"] and path == "/apps/develop" and credential is None:
                advanced["done"] = True
                clock["now"] += 2
                quota.reserve("installation:100:rest")
            return result

        with patch.object(gh.time, "time", side_effect=lambda: clock["now"]), \
                patch.object(self.apps, "call", side_effect=call):
            confirmation = gh.ensure_audit_refresh(cfg, record)
        self.assertTrue(advanced["done"])
        self.assertEqual(confirmation["checked_at"], start + 43202)
        self.assertEqual(json.loads(self.audit_path().read_text())["observed_at"], start + 43202)

    def test_audit_apps_reads_time_after_network_requests(self):
        start = 1_800_000_000
        with patch.object(gh.time, "time", return_value=start):
            self.enroll()
        clock = {"now": start + 100}
        quota = gh.gh_budget.Budget()
        with patch.object(gh.time, "time", side_effect=lambda: clock["now"]):
            quota.reserve("anonymous:api.github.com")
        original = self.apps.call
        advanced = {"done": False}

        def call(step, method, path, credential, **kwargs):
            result = original(step, method, path, credential, **kwargs)
            if not advanced["done"] and path == "/apps/develop" and credential is None:
                advanced["done"] = True
                clock["now"] += 2
                quota.reserve("installation:100:rest")
            return result

        with patch.object(gh.time, "time", side_effect=lambda: clock["now"]), \
                patch.object(self.apps, "call", side_effect=call):
            gh.audit_apps()
        self.assertTrue(advanced["done"])
        self.assertEqual(json.loads(self.audit_path().read_text())["checked_at"], start + 102)

    def test_audit_success_with_zero_remaining_defers_next_audit(self):
        start = 1_800_000_000
        reset = start + 900
        original = self.apps.call

        def remaining_zero(step, method, path, credential, **kwargs):
            result = original(step, method, path, credential, **kwargs)
            if credential is None:
                self.apps.last_meta = {"remaining": 0, "reset": reset}
            return result

        with patch.object(self.apps, "call", side_effect=remaining_zero), \
                patch.object(gh.time, "time", return_value=start):
            self.enroll()
        cfg, record = self.current_binding()
        self.assertEqual(json.loads(self.quota_path().read_text())["scopes"]
                         ["anonymous:api.github.com"]["until"], reset)
        self.apps.log.clear()
        with patch.object(gh.time, "time", return_value=start + 100):
            self.assertEqual(gh.status(), record)
        self.assertTrue(self.apps.log)
        self.assertTrue(all(call[3] is not None for call in self.apps.log))
        self.apps.log.clear()
        with patch.object(gh.time, "time", return_value=start + 101):
            with self.assertRaises(gh.RateLimited) as error:
                gh.audit_apps()
        self.assertEqual(error.exception.until, reset)
        self.assertFalse(self.apps.log)
        with patch.object(gh.time, "time", return_value=reset):
            gh.audit_apps()
        self.assertFalse(json.loads(self.quota_path().read_text())["scopes"])

    def test_audit_tamper_binding_change_and_privacy_violation(self):
        start = 1_800_000_000
        with patch.object(gh.time, "time", return_value=start):
            self.enroll()
        path = self.audit_path()
        original = path.read_text()
        data = json.loads(original)
        data["apps"]["develop"]["installation_id"] = 999
        path.write_text(json.dumps(data))
        handler = Mock()
        handler.run.return_value = {"ok": True}
        with patch.object(gh.time, "time", return_value=start + 10):
            with self.assertRaises(gh.Failure):
                gh.status()
            with patch.dict(sys.modules, gh_issues=handler):
                with self.assertRaises(gh.Failure):
                    self.invoke("assign", b'{"n":1}')
                handler.run.assert_not_called()
                self.assertEqual(self.invoke("queue"), {"ok": True})
        path.write_text(original)
        manifest = json.loads(MANIFEST.read_text())
        changed = json.loads(json.dumps(manifest))
        changed["context"]["workflow"]["visibility"] = "public"
        MANIFEST.write_text(json.dumps(changed))
        with patch.object(gh.time, "time", return_value=start + 11):
            with self.assertRaisesRegex(gh.Failure, "Привязка"):
                gh.status()
        MANIFEST.write_text(json.dumps(manifest))
        self.apps.apps["develop"].responses["/app"]["public"] = True
        with patch.object(gh.time, "time", return_value=start + 12):
            with self.assertRaises(gh.PrivacyViolation):
                gh.status()
        self.assertEqual(json.loads(path.read_text())["state"], "invalidated")
        self.apps.apps["develop"].responses["/app"].pop("public")
        with patch.object(gh.time, "time", return_value=start + 13):
            with self.assertRaisesRegex(gh.Failure, "отменено"):
                gh.status()
            gh.audit_apps()
            self.assertEqual(json.loads(path.read_text())["state"], "confirmed")
            failure = gh.Failure("неожиданный HTTP 200")
            failure.status = 200
            self.apps.apps["develop"].responses["/apps/develop"] = failure
            with self.assertRaises(gh.PrivacyViolation):
                gh.audit_apps()
        self.assertEqual(json.loads(path.read_text())["state"], "invalidated")

    def test_explicit_audit_repairs_corrupt_confirmation(self):
        start = 1_800_000_000
        with patch.object(gh.time, "time", return_value=start):
            self.enroll()
        path = self.audit_path()
        for corrupted in (b"{broken", json.dumps({"schema_version": 1, "state": "bogus"}).encode()):
            path.write_bytes(corrupted)
            with patch.object(gh.time, "time", return_value=start + 10):
                with self.assertRaises(gh.Failure):
                    gh.status()
                handler = Mock()
                handler.run.return_value = {"ok": True}
                with patch.dict(sys.modules, gh_issues=handler):
                    with self.assertRaises(gh.Failure):
                        self.invoke("assign", b'{"n":1}')
                    handler.run.assert_not_called()
                    self.assertEqual(self.invoke("queue"), {"ok": True})
                gh.audit_apps()
                self.assertEqual(json.loads(path.read_text())["state"], "confirmed")
                self.assertEqual(gh.status()["repo_id"], 20)

    def test_zero_remaining_success_persists_when_later_check_fails(self):
        start = 1_800_000_000
        reset = start + 900
        with patch.object(gh.time, "time", return_value=start):
            self.enroll()
        original = self.apps.call

        def first_role_zero_then_fail(step, method, path, credential, **kwargs):
            if path == "/apps/code-review" and credential is None:
                raise gh.Failure("нет доступа")
            result = original(step, method, path, credential, **kwargs)
            if path == "/apps/develop" and credential is None:
                self.apps.last_meta = {"remaining": 0, "reset": reset}
            return result

        self.apps.log.clear()
        with patch.object(self.apps, "call", side_effect=first_role_zero_then_fail), \
                patch.object(gh.time, "time", return_value=start + 10):
            with self.assertRaises(gh.Failure):
                gh.audit_apps()
        entry = json.loads(self.quota_path().read_text())["scopes"]["anonymous:api.github.com"]
        self.assertEqual((entry["until"], entry["role"]), (reset, "develop"))
        self.apps.log.clear()
        with patch.object(gh.time, "time", return_value=start + 11):
            with self.assertRaises(gh.RateLimited) as error:
                gh.audit_apps()
        self.assertEqual((error.exception.until, error.exception.role), (reset, "develop"))
        self.assertFalse(self.apps.log)

    def test_issue_approval_confirm_requires_valid_audit(self):
        start = 1_800_000_000
        with patch.object(gh.time, "time", return_value=start):
            self.enroll()
        cfg, record = self.current_binding()
        handler = Mock(return_value={"ok": True})
        with patch.object(gh.time, "time", return_value=start + 86401), \
                contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(gh.Failure, "истёк"):
                gh.execute(cfg, record, handler, "issue-approve",
                           {"ids": [1], "confirm": True, "planID": "plan"}, local=False)
            handler.assert_not_called()
            gh.execute(cfg, record, handler, "issue-approve",
                       {"ids": [1], "confirm": False}, local=False)
        handler.assert_called_once()


class StorageTests(unittest.TestCase):
    def test_both_connect_modes_and_status_verify_the_same_binding(self):
        for interactive in (True, False):
            keychain, api = FakeKeychain(), TwoApps()
            fields = ["example/work", "да", "test-mac", "11", "12", "one.pem", "two.pem"]
            with (
                self.subTest(interactive=interactive), checkout(),
                patch.dict(os.environ, {} if interactive else SETUP_ENV),
                patch.object(gh, "operator_tty", return_value=contextlib.nullcontext(None)) as tty,
                patch.object(gh, "tty_line", side_effect=fields),
                patch.object(gh, "read_pem", side_effect=KEYS.values()),
                patch.object(gh, "Keychain", return_value=keychain),
                patch.object(gh, "GitHub", return_value=api),
                patch.object(gh, "app_jwt", side_effect=list(gh.ROLES) * 2),
                contextlib.redirect_stderr(io.StringIO()),
            ):
                gh.connect_apps()
                self.assertEqual(tty.call_count, int(interactive))
                self.assertEqual(json.loads(MANIFEST.read_bytes()), CFG)
                before = MANIFEST.stat()
                keychain.events.clear()
                gh.status()
                self.assertEqual(MANIFEST.stat().st_mtime_ns, before.st_mtime_ns)
                self.assertEqual(keychain.events, [("query", label(role)) for role in gh.ROLES])
                self.assertEqual(len(api.log), 22)
                self.assertEqual(sum(1 for call in api.log[:12] if call[3] is None), 2)
                self.assertEqual(sum(1 for call in api.log[12:] if call[3] is None), 0)

    def run_setup(self, keychain, validator=None, rename=None):
        with (
            patch.dict(os.environ),
            patch.object(gh, "operator_tty", return_value=contextlib.nullcontext(None)),
            patch.object(gh, "setup_input", return_value=(deepcopy(CFG), KEYS)),
            patch.object(gh, "Keychain", return_value=keychain),
            patch.object(gh, "GitHub", return_value=object()),
            patch.object(gh, "verify_both", side_effect=validator),
            patch.object(gh.os, "replace", side_effect=rename, wraps=os.replace),
        ):
            for name in (gh.SETUP_MODE_ENV, *gh.SETUP_ENV):
                os.environ.pop(name, None)
            gh.connect_apps()

    def test_interactive_storage_fixture_does_not_read_environment_pem_paths(self):
        keychain = FakeKeychain()
        with (
            checkout(),
            patch.dict(os.environ, SETUP_ENV),
            patch.object(gh, "read_pem", side_effect=AssertionError("Unexpected PEM read")) as read,
        ):
            self.run_setup(keychain)
            self.assertEqual(gh.snapshot(gh.Store("github"))[0], CFG)
        read.assert_not_called()
        self.assertEqual(keychain.entries, {label(role): key for role, key in KEYS.items()})

    def put(self, cfg):
        path = MANIFEST
        for directory in reversed(path.parents):
            directory.mkdir(mode=0o700, exist_ok=True)
        path.write_text(json.dumps(cfg), encoding="utf-8")
        path.chmod(0o600)
        return path

    def test_update_keeps_context_and_inactive_providers_per_role(self):
        old, expected = deepcopy(OLD), deepcopy(CFG)
        for cfg in (old, expected):
            cfg["context"] = {"notes": ["opaque-note" * 500, {"provider": True}]}
            for role in gh.ROLES:
                cfg["apps"][role]["credentials"]["future"] = {"account": [role, "opaque-account"]}
        with checkout(), contextlib.redirect_stderr(io.StringIO()) as err, contextlib.redirect_stdout(io.StringIO()) as out:
            self.put(old)
            keychain = FakeKeychain()
            self.run_setup(keychain)
            self.assertEqual(gh.snapshot(gh.Store("github"))[0], expected)
            self.assertEqual(keychain.entries, {label(role): key for role, key in KEYS.items()})
        self.assertNotIn("opaque", out.getvalue() + err.getvalue())

    def test_wrong_schema_blocks_both_commands_before_prompt_or_keychain(self):
        app = "apps.develop."
        credentials = app + "credentials."
        active = credentials + "macos_keychain"
        cases = [
            ("schema_version", [1, 2.0, True, "2", 3]),
            ("unknown", [{}]), ("context", [[]]), ("repository.extra", ["opaque"]),
            ("apps.other", [{}]), (app + "unknown", [0]),
            (app + "app_id", [11, True, "0", "-1", "01", " 11", "12", "١", str(2**63)]),
            (credentials + "provider", ["future", None]),
            (credentials + "future", [[]]), (active, [None, {}]),
            (active + ".account", ["opaque"]), (active + ".extra", [{}]),
            (active + ".service", [label("code-review"), "gh/example/work/develop/other/key-01", "opaque"]),
        ]
        for field, values in cases:
            for value in values:
                cfg = deepcopy(CFG)
                parts = field.split(".")
                node = cfg
                for part in parts[:-1]:
                    node = node[part]
                node[parts[-1]] = value
                with (
                    self.subTest(field=field, value=value),
                    patch.dict(os.environ, {}, clear=True),
                    patch.object(gh, "Store") as store,
                    patch.object(gh, "operator_tty") as tty,
                    patch.object(gh, "Keychain") as keychain,
                ):
                    store.return_value.snapshot.return_value = (cfg, None)
                    for command in (gh.connect_apps, gh.status):
                        with self.assertRaises(gh.Failure) as error:
                            command()
                        self.assertNotIn("opaque", str(error.exception))
                    store.return_value.locked.assert_not_called()
                    tty.assert_not_called()
                    keychain.assert_not_called()

    def test_duplicate_fields_stop_before_input(self):
        with (
            checkout(), patch.object(gh, "operator_tty") as tty,
            patch.object(gh, "Keychain") as keychain,
        ):
            path = self.put(CFG)
            path.write_bytes(b'{"schema_version":2,' + path.read_bytes()[1:])
            before = path.read_bytes()
            for command in (gh.connect_apps, gh.status):
                with self.assertRaises(gh.Failure):
                    command()
            self.assertEqual(path.read_bytes(), before)
            tty.assert_not_called()
            keychain.assert_not_called()

    def test_status_missing_key_does_not_try_another_credential_or_write(self):
        with checkout(), patch.dict(os.environ, {"GH_TOKEN": TOKEN}):
            path = self.put(CFG)
            before = path.read_bytes()
            keychain = FakeKeychain({label("develop"): KEYS["develop"]})
            with (
                patch.object(gh, "Keychain", return_value=keychain),
                patch.object(gh, "GitHub") as api,
                self.assertRaisesRegex(gh.Failure, "code-review"),
            ):
                gh.status()
            api.assert_not_called()
            self.assertEqual(keychain.events, [("query", label(role)) for role in gh.ROLES])
            self.assertEqual(path.read_bytes(), before)

    def test_atomic_private_setup_and_idempotent_retry(self):
        with checkout():
            keychain = FakeKeychain({label("develop"): KEYS["develop"]})

            def validate(api, cfg, keys, **kwargs):
                self.assertEqual(cfg, CFG)
                self.assertEqual(keys, KEYS)
                self.assertFalse(any(event[0] == "create" for event in keychain.events))

            self.run_setup(keychain, validate)
            config = MANIFEST
            inode = config.stat().st_ino
            self.assertEqual(stat.S_IMODE(config.stat().st_mode), 0o600)
            self.assertEqual(gh.snapshot(gh.Store("github"))[0], CFG)
            self.assertNotIn(KEYS["develop"], config.read_bytes())
            self.assertNotIn(KEYS["code-review"], config.read_bytes())
            self.assertEqual(keychain.entries, {label(role): key for role, key in KEYS.items()})
            self.assertEqual(list(MANIFEST.parent.glob("*tmp*")), [])
            keychain.events.clear()
            self.run_setup(keychain, validate)
            self.assertEqual(config.stat().st_ino, inode)
            self.assertFalse(any(event[0] == "create" for event in keychain.events))

    def test_second_role_validation_failure_never_writes_keys_or_config(self):
        with checkout():
            path = self.put(OLD)
            before = path.read_bytes()
            keychain = FakeKeychain()
            log = []

            def second_role_fails(api, cfg, keys, **kwargs):
                with patch.object(gh, "app_jwt", return_value="mock-jwt"):
                    gh.verify_role(API("develop", log), cfg, "develop", keys["develop"], audit=True)
                    gh.verify_role(API("code-review", log, {"/app": {"id": 13}}),
                                   cfg, "code-review", keys["code-review"], audit=True)

            with self.assertRaises(gh.Failure):
                self.run_setup(keychain, second_role_fails)
            self.assertEqual(log[-1][0], "code-review")
            self.assertEqual(path.read_bytes(), before)
            self.assertEqual(keychain.entries, {})
            self.assertTrue(all(event[0] == "query" for event in keychain.events))

    def test_mismatch_refused_without_writes_or_network(self):
        with checkout():
            mismatch = b"existing-unrelated-synthetic-data"
            keychain = FakeKeychain({label("develop"): mismatch})
            with self.assertRaisesRegex(gh.Failure, "другой PEM") as failure:
                self.run_setup(keychain, lambda *args: self.fail("unexpected verification"))
            self.assertNotIn(mismatch.decode(), str(failure.exception))
            self.assertEqual(keychain.entries, {label("develop"): mismatch})
            self.assertFalse(MANIFEST.exists())

    def test_preserves_old_config_and_both_existing_and_new_keys_after_commit_failure(self):
        with checkout():
            path = self.put(OLD)
            before = path.read_bytes()
            existing = {label("code-review"): KEYS["code-review"]}
            keychain = FakeKeychain(existing)
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(gh.Failure):
                self.run_setup(keychain, rename=OSError("internal failure"))
            self.assertEqual(keychain.entries, {**existing, label("develop"): KEYS["develop"]})
            self.assertEqual(path.read_bytes(), before)
            self.assertEqual(list(MANIFEST.parent.glob("*tmp*")), [])

    def test_partial_keychain_failure_allows_same_pem_retry(self):
        with checkout():
            keychain = FakeKeychain(fail_create=True)
            output = io.StringIO()
            with contextlib.redirect_stderr(output):
                with self.assertRaises(gh.Failure):
                    self.run_setup(keychain)
            self.assertIn("Записи Keychain не удалены", output.getvalue())
            self.assertIn("те же PEM", output.getvalue())
            self.assertNotIn(KEYS["develop"].decode(), output.getvalue())
            self.assertFalse(MANIFEST.exists())
            self.assertEqual(keychain.entries, {label("develop"): KEYS["develop"]})
            keychain.fail_create = False
            self.run_setup(keychain)
            self.assertEqual(gh.snapshot(gh.Store("github"))[0], CFG)

    def test_checkout_a_fails_after_checkout_b_adopts_its_keys(self):
        with checkout() as checkout_a, tempfile.TemporaryDirectory() as checkout_b:
            init_checkout(Path(checkout_b))
            path = self.put(OLD)
            before = path.read_bytes()
            keychain = FakeKeychain()

            def adopt_then_fail(*args, **kwargs):
                os.chdir(checkout_b)
                try:
                    self.run_setup(keychain)
                    self.assertEqual(gh.snapshot(gh.Store("github"))[0], CFG)
                finally:
                    os.chdir(checkout_a)
                raise OSError("setup A manifest failure")

            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(gh.Failure):
                self.run_setup(keychain, rename=adopt_then_fail)
            self.assertEqual(path.read_bytes(), before)
            self.assertEqual(json.loads((Path(checkout_b) / MANIFEST).read_bytes()), CFG)
            self.assertEqual(keychain.entries, {label(role): key for role, key in KEYS.items()})

    def test_duplicate_add_reuses_identical_pem_or_refuses_different_pem(self):
        for competing in (KEYS["develop"], b"different-synthetic-pem"):
            with self.subTest(same=competing == KEYS["develop"]), checkout():
                keychain = FakeKeychain()

                def validate(*args, **kwargs):
                    keychain.entries[label("develop")] = competing

                if competing == KEYS["develop"]:
                    self.run_setup(keychain, validate)
                    self.assertEqual(gh.snapshot(gh.Store("github"))[0], CFG)
                    self.assertEqual(keychain.entries[label("code-review")], KEYS["code-review"])
                else:
                    with contextlib.redirect_stderr(io.StringIO()), self.assertRaisesRegex(gh.Failure, "другой PEM"):
                        self.run_setup(keychain, validate)
                    self.assertFalse(MANIFEST.exists())
                    self.assertNotIn(label("code-review"), keychain.entries)
                self.assertEqual(keychain.entries[label("develop")], competing)

    def test_changed_manifest_during_setup_is_not_overwritten(self):
        with checkout():
            path = self.put(OLD)
            keychain = FakeKeychain()

            def validate(*args, **kwargs):
                path.write_bytes(b"independent change")

            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(gh.Failure):
                self.run_setup(keychain, validate)
            self.assertEqual(path.read_bytes(), b"independent change")
            self.assertEqual(keychain.entries, {})

    def test_interrupt_after_atomic_replace_does_not_roll_back_active_keys(self):
        with checkout():
            self.put(OLD)
            keychain = FakeKeychain()
            replace = os.replace

            def interrupt(a, b, **kwargs):
                replace(a, b, **kwargs)
                raise KeyboardInterrupt

            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(KeyboardInterrupt):
                self.run_setup(keychain, rename=interrupt)
            self.assertEqual(gh.snapshot(gh.Store("github"))[0], CFG)
            self.assertEqual(keychain.entries, {label(role): key for role, key in KEYS.items()})

    def test_status_uses_atomic_snapshot_without_creating_lock_or_writing(self):
        with checkout():
            path = self.put(CFG)
            keychain = FakeKeychain({label(role): key for role, key in KEYS.items()})
            before = path.stat()
            with (
                patch.object(gh, "Keychain", return_value=keychain),
                patch.object(gh, "GitHub", return_value=object()),
                patch.object(gh, "verify_both") as verify,
            ):
                gh.status()
            self.assertEqual(verify.call_args.args[1:], (CFG, KEYS))
            self.assertEqual(list(path.parent.iterdir()), [path])
            self.assertEqual(path.stat().st_mtime_ns, before.st_mtime_ns)
            self.assertTrue(all(event[0] == "query" for event in keychain.events))

    def test_symlinks_nonprivate_snapshot_and_concurrent_lock_rejected(self):
        with checkout():
            path = self.put(CFG)
            path.chmod(0o644)
            with self.assertRaises(gh.Failure):
                gh.snapshot(gh.Store("github"))
            path.unlink()
            path.symlink_to("missing")
            with self.assertRaises(gh.Failure):
                gh.snapshot(gh.Store("github"))
            path.unlink()
            store = gh.Store("github")
            with store.locked(), self.assertRaises(gh.Failure):
                with store.locked():
                    self.fail("concurrent lock accepted")

    @unittest.skipUnless(sys.platform == "darwin", "расширенный ACL Darwin")
    def test_darwin_inherited_read_acl_rejected_even_with_mode_0600(self):
        with checkout():
            self.put(CFG).unlink()
            subprocess.run(
                ["/bin/chmod", "+a", "group:everyone allow read,file_inherit", str(MANIFEST.parent)],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            )
            config = self.put(CFG)
            self.assertEqual(stat.S_IMODE(config.stat().st_mode), 0o600)
            with self.assertRaises(gh.Failure):
                gh.snapshot(gh.Store("github"))
            config.unlink()
            keychain = FakeKeychain()
            with self.assertRaises(gh.Failure):
                self.run_setup(keychain)
            self.assertFalse(config.exists())
            self.assertFalse(keychain.entries)


class SetupInputTests(unittest.TestCase):
    def test_unknown_parameters_never_prompt_or_read_storage(self):
        for values in (
            {**SETUP_ENV, "GH_APPS_UNKNOWN": "opaque"},
            {"GH_APPS_REPO": "opaque"},
        ):
            with (
                self.subTest(names=list(values)), patch.dict(os.environ, values, clear=True),
                patch.object(gh, "Store") as store, patch.object(gh, "operator_tty") as tty,
            ):
                for command in (gh.connect_apps, gh.status):
                    with self.assertRaises(gh.Failure) as error:
                        command()
                    self.assertNotIn("opaque", str(error.exception))
                store.assert_not_called()
                tty.assert_not_called()

    def test_identical_ids_rejected_before_reading_any_key(self):
        with patch.object(gh, "read_pem") as read:
            with self.assertRaisesRegex(gh.Failure, "разные App ID"):
                gh.setup_from_env({**SETUP_ENV, "GH_APPS_CODE_REVIEW_APP_ID": "11"})
            with (
                patch.object(gh, "tty_line", side_effect=["example/work", "да", "mac", "11", "11"]),
                self.assertRaisesRegex(gh.Failure, "разные App ID"),
            ):
                gh.setup_input(object())
            read.assert_not_called()

    def test_environment_uses_same_binding_and_passes_paths_literally(self):
        cfg, paths = gh.setup_from_env(SETUP_ENV)
        self.assertEqual(cfg, CFG)
        self.assertEqual(paths, {
            "develop": "/somewhere/Dev Agent.pem",
            "code-review": "/somewhere/Review Agent.pem ",
        })
        self.assertIsNone(gh.setup_from_env({"GH_TOKEN": TOKEN}))

    def test_environment_fails_before_interactive_prompt_or_storage_if_incomplete(self):
        for values, expected in (
            ({"GH_APPS_REPOSITORY": "example/work"}, "GH_APPS_NONINTERACTIVE=1"),
            ({"GH_APPS_NONINTERACTIVE": "1"}, "GH_APPS_DEVELOP_PEM_PATH"),
        ):
            with (
                self.subTest(expected=expected),
                patch.dict(os.environ, values, clear=True),
                patch.object(gh, "operator_tty") as tty,
                patch.object(gh.Store, "locked") as lock,
                self.assertRaisesRegex(gh.Failure, expected),
            ):
                gh.connect_apps()
            tty.assert_not_called()
            lock.assert_not_called()

    def test_environment_rejects_embedded_pem_without_leaking_its_contents(self):
        actual = "-----BEGIN PRIVATE KEY-----\nsynthetic-private-marker\n-----END PRIVATE KEY-----"
        with self.assertRaisesRegex(gh.Failure, "GH_APPS_DEVELOP_PEM_PATH") as error:
            gh.setup_from_env({**SETUP_ENV, "GH_APPS_DEVELOP_PEM_PATH": actual})
        self.assertNotIn("synthetic-private-marker", str(error.exception))

    def test_noninteractive_setup_skips_tty_and_checks_both_roles_before_installing(self):
        keychain = FakeKeychain()
        with (
            patch.dict(os.environ, SETUP_ENV, clear=True),
            patch.object(gh, "operator_tty") as tty,
            patch.object(gh, "setup_key", side_effect=KEYS.values()) as keys,
            patch.object(gh.Store, "locked", return_value=contextlib.nullcontext("lock")),
            patch.object(gh, "snapshot", return_value=(None, None)),
            patch.object(gh, "origin"),
            patch.object(gh, "Keychain", return_value=keychain),
            patch.object(gh, "GitHub", return_value="api"),
            patch.object(gh, "verify_both") as verify,
            patch.object(gh.Store, "stage") as stage,
            patch.object(gh, "install_keys") as install,
            contextlib.redirect_stderr(io.StringIO()) as output,
        ):
            verify.side_effect = lambda *args, **kwargs: install.assert_not_called()
            gh.connect_apps()
        tty.assert_not_called()
        self.assertEqual(verify.call_args.args, ("api", CFG, KEYS))
        self.assertEqual(verify.call_args.kwargs["audit"], True)
        self.assertEqual(verify.call_args.kwargs["persist"], False)
        self.assertNotIn("now", verify.call_args.kwargs)
        stage.assert_called_once_with(CFG, None, "lock")
        install.assert_called_once()
        self.assertEqual([call.args for call in keys.call_args_list], [
            ("develop", SETUP_ENV["GH_APPS_DEVELOP_PEM_PATH"]),
            ("code-review", SETUP_ENV["GH_APPS_CODE_REVIEW_PEM_PATH"]),
        ])
        self.assertEqual(output.getvalue(), "Выбран репозиторий GitHub: example/work\n")

    def test_pasted_identifiers_tolerate_boundary_whitespace_but_paths_stay_literal(self):
        paths = ["~/Keys/Dev Agent.pem", "~/Keys/Review Agent.pem "]
        fields = [
            " https://github.com/owner/ai-toolchain-apps-sandbox\u00a0",
            "да", " mac-G1W71", "\t11", "12 ", *paths,
        ]
        with (
            patch.object(gh, "tty_line", side_effect=fields) as read,
            patch.object(gh, "read_pem", side_effect=KEYS.values()) as pem,
        ):
            cfg, keys = gh.setup_input(object())
        self.assertEqual(cfg, gh.configuration(
            "owner", "ai-toolchain-apps-sandbox", "mac-G1W71", {"develop": "11", "code-review": "12"},
        ))
        self.assertEqual(keys, KEYS)
        self.assertIn("owner/ai-toolchain-apps-sandbox", read.call_args_list[1].args[1])
        self.assertEqual([call.args[0] for call in pem.call_args_list], paths)
        self.assertEqual([call.args[1] for call in read.call_args_list[3:5]], [
            "Укажите App ID для роли агента develop: ",
            "Укажите App ID для роли агента code-review: ",
        ])
        self.assertEqual([call.args[1] for call in read.call_args_list[-2:]], [
            "Укажите путь к PEM-файлу для роли агента develop: ",
            "Укажите путь к PEM-файлу для роли агента code-review: ",
        ])

    def test_wrapped_repository_consumes_one_paste_without_touching_following_field(self):
        master, slave = pty.openpty()
        try:
            os.write(
                master,
                b"\x1b[200~https://github.com/owner/ai-\n"
                b"  toolchain-apps-sandbox\x1b[201~\n"
                b"workstation-01\n",
            )
            with os.fdopen(slave, "rb", buffering=0, closefd=False) as terminal:
                value = gh.tty_line(terminal, "Repository", join_wrapped=True)
                self.assertEqual(gh.repository_input(value), ("owner", "ai-toolchain-apps-sandbox"))
                self.assertEqual(gh.tty_line(terminal, "Workstation"), "workstation-01")
        finally:
            os.close(slave)
            os.close(master)

    def test_marked_multiline_value_is_not_split_into_fields(self):
        for value, wrap in (
            (b"https://github.com/owner/sandbox\nhttps://github.com/owner/other", True),
            (b"workstation\n123", False),
        ):
            terminal = io.BytesIO(b"\x1b[200~" + value + b"\x1b[201~\nseparate-answer\n")
            terminal.fileno = lambda: 3
            with (
                self.subTest(wrap=wrap),
                patch.object(gh.os, "write"),
                patch.object(gh.select, "select", return_value=([], [], [])),
            ):
                with self.assertRaises(gh.Failure):
                    entered = gh.tty_line(terminal, "Value", join_wrapped=wrap)
                    if wrap:
                        gh.repository_input(entered)
                self.assertEqual(gh.tty_line(terminal, "Other"), "separate-answer")

    def test_unmarked_multiline_input_at_workstation_is_rejected(self):
        master, slave = pty.openpty()
        try:
            os.write(master, b"workstation-01\n6055932\n6055948\n")
            with os.fdopen(slave, "rb", buffering=0, closefd=False) as terminal:
                with self.assertRaisesRegex(gh.Failure, "дополнительные строки"):
                    gh.tty_line(terminal, "Метка рабочего места: ")
        finally:
            os.close(slave)
            os.close(master)

    def test_unmarked_url_continuation_does_not_confirm_or_reach_other_fields(self):
        with (
            patch.object(gh, "tty_line", side_effect=[
                "https://github.com/owner/ai-", "toolchain-apps-sandbox",
            ]) as tty,
            patch.object(gh, "read_pem") as read,
            self.assertRaisesRegex(gh.Failure, "не подтверждён"),
        ):
            gh.setup_input(object())
        self.assertEqual(tty.call_count, 2)
        read.assert_not_called()

    def test_repository_url_accepts_shorthand_and_https_clone_url(self):
        for value in ("owner/sandbox", "https://github.com/owner/sandbox.git"):
            self.assertEqual(gh.repository_input(value), ("owner", "sandbox"))

    def test_invalid_repo_does_not_prompt_for_pem(self):
        for url in (
            "own er/sandbox",
            "https://github.com.example.com/owner/sandbox",
            "https://github.com@another.example/owner/sandbox",
            "https://github.com/owner/sandbox/issues",
            "https://github.com/owner/sandbox?foo=bar",
            "https://github.com/owner/..",
        ):
            with (
                self.subTest(url=url),
                patch.object(gh, "tty_line", return_value=url) as tty,
                patch.object(gh, "read_pem") as read,
                self.assertRaisesRegex(gh.Failure, "репозитори"),
            ):
                gh.setup_input(object())
            tty.assert_called_once()
            read.assert_not_called()


class SecretBoundaryTests(unittest.TestCase):
    def test_keychain_add_uses_native_secret_bytes_without_delete_handle(self):
        keychain = object.__new__(gh.Keychain)
        keychain.default = ctypes.c_void_p(1)

        def fake_add(keychain_id, service_len, service, account_len, account, length, pem, item):
            self.assertEqual(keychain_id.value, 1)
            self.assertEqual(service.decode(), label("develop"))
            self.assertEqual(service_len, len(service))
            self.assertEqual(account, gh.ACCOUNT)
            self.assertEqual(account_len, len(account))
            self.assertEqual(pem, KEYS["develop"])
            self.assertEqual(length, len(pem))
            self.assertIsNone(item)
            return 0

        with patch.object(keychain, "add", create=True, side_effect=fake_add):
            self.assertTrue(keychain.create(label("develop"), KEYS["develop"]))
        with patch.object(keychain, "add", create=True, return_value=keychain.DUPLICATE):
            self.assertFalse(keychain.create(label("develop"), KEYS["develop"]))

    def test_incorrect_pem_diagnostic_does_not_echo_path_and_does_not_remove_file(self):
        with temporary_cwd(), tempfile.TemporaryDirectory() as outside:
            path = Path(outside) / "sensitive-local-path"
            path.write_bytes(b"synthetic-bad-pem")
            with self.assertRaises(gh.Failure) as failure:
                gh.read_pem(str(path))
            self.assertNotIn(str(path), str(failure.exception))
            self.assertEqual(path.read_bytes(), b"synthetic-bad-pem")

    def test_rejects_checkout_paths_before_open_and_accepts_real_external_file(self):
        pem = b"-----BEGIN RSA PRIVATE KEY-----\nQUJD\n-----END RSA PRIVATE KEY-----\n"
        with temporary_cwd() as checkout, tempfile.TemporaryDirectory() as outside:
            parent = checkout / "inside"
            parent.mkdir()
            local = parent / "synthetic.pem"
            local.write_bytes(pem)
            alias = Path(outside) / "alias"
            alias.symlink_to(parent, target_is_directory=True)
            for path in (local, Path("inside") / local.name, alias / local.name):
                with self.subTest(path=path), patch.object(gh.os, "open", wraps=os.open) as op:
                    with self.assertRaisesRegex(gh.Failure, "вне рабочей копии"):
                        gh.read_pem(str(path))
                    self.assertNotIn(local.name, [call.args[0] for call in op.call_args_list])
            external = Path(outside) / "outside.pem"
            external.write_bytes(pem)
            self.assertEqual(gh.read_pem(str(external)), pem)
            final_link = Path(outside) / "link.pem"
            final_link.symlink_to(external)
            with self.assertRaisesRegex(gh.Failure, "Символические ссылки"):
                gh.read_pem(str(final_link))
            cross_link = Path(outside) / "hardlink.pem"
            os.link(local, cross_link)
            with self.assertRaisesRegex(gh.Failure, "без жёстких ссылок"):
                gh.read_pem(str(cross_link))

    def test_visible_prompt_and_sigterm_leave_tty_settings_unchanged(self):
        master, slave = pty.openpty()
        child = None
        try:
            termios_state = termios.tcgetattr(slave)
            termios_state[3] |= termios.ECHO
            termios.tcsetattr(slave, termios.TCSANOW, termios_state)
            code = """
import importlib.util, os, sys
spec = importlib.util.spec_from_file_location('gh_cli', sys.argv[1])
gh = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gh)
gh.sys.platform = 'darwin'
open_file = os.open
os.open = lambda path, *args, **kwargs: os.dup(0) if path == '/dev/tty' else open_file(path, *args, **kwargs)
def prompt():
    with gh.handle_sigterm(), gh.operator_tty() as tty:
        gh.tty_line(tty, 'synthetic-pty-prompt: ')
gh.connect_apps = prompt
sys.exit(gh.main(['connect-apps']))
"""
            child = subprocess.Popen(
                [sys.executable, "-I", "-B", "-c", code, SPEC.origin], stdin=slave,
                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, start_new_session=True,
            )
            output, deadline = b"", time.monotonic() + 5
            while b"synthetic-pty-prompt: " not in output:
                wait = max(0, deadline - time.monotonic())
                if not select.select([master], [], [], wait)[0] or child.poll() is not None:
                    self.fail("Приглашение не появилось.")
                output += os.read(master, 4096)
            self.assertIn(b"\x1b[?2004h", output)
            self.assertEqual(termios.tcgetattr(slave), termios_state)
            child.send_signal(signal.SIGTERM)
            _, stderr = child.communicate(timeout=5)
            self.assertEqual(child.returncode, -signal.SIGTERM, stderr)
            self.assertEqual(termios.tcgetattr(slave), termios_state)
            self.assertTrue(select.select([master], [], [], 1)[0])
            self.assertIn(b"\x1b[?2004l", os.read(master, 4096))
        finally:
            os.close(slave)
            os.close(master)
            if child is not None:
                if child.poll() is None:
                    child.kill()
                child.communicate(timeout=5)

    def test_fallback_errors_never_dump_exception_or_argv(self):
        err = io.StringIO()
        with (
            contextlib.redirect_stderr(err),
            patch.object(gh.sys, "platform", "darwin"),
            patch.object(gh.resource, "setrlimit"),
            patch.object(gh, "Store", side_effect=ValueError(TOKEN)),
        ):
            self.assertEqual(gh.main(["status"]), 1)
            self.assertEqual(gh.main(["status", TOKEN]), 2)
        self.assertNotIn(TOKEN, err.getvalue())
        self.assertNotIn("Traceback", err.getvalue())

    @unittest.skipUnless(Path("/usr/bin/openssl").is_file(), "нужен системный OpenSSL")
    def test_rs256_anonymously_generated_key_and_argv_boundary(self):
        env = {**gh.SAFE_ENV, "OPENSSL_CONF": "/dev/null"}
        pem = subprocess.check_output(
            ["/usr/bin/openssl", "genrsa", "2048"], env=env, stderr=subprocess.DEVNULL,
        )
        with patch.object(gh.subprocess, "run", wraps=subprocess.run) as run:
            jwt = gh.app_jwt(11, pem)
        args, kwargs = run.call_args
        self.assertEqual(kwargs["input"], pem)
        self.assertEqual(kwargs["env"], env)
        self.assertNotIn(pem.strip(), os.fsencode(" ".join(args[0])))
        self.assertEqual(len(kwargs["pass_fds"]), 1)
        secret_fd_path = args[0][args[0].index("-sign") + 1]
        self.assertEqual(secret_fd_path, "/dev/stdin")
        header, payload, signature = jwt.split(".")

        def decode(value):
            return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))

        self.assertEqual(json.loads(decode(header)), {"alg": "RS256", "typ": "JWT"})
        self.assertEqual(json.loads(decode(payload))["iss"], "11")
        public = subprocess.run(
            ["/usr/bin/openssl", "rsa", "-pubout"], input=pem, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, env=env, check=True,
        ).stdout
        public_fd, public_write = os.pipe()
        sig_fd, sig_write = os.pipe()
        try:
            os.write(public_write, public)
            os.write(sig_write, decode(signature))
        finally:
            os.close(public_write)
            os.close(sig_write)
        try:
            verified = subprocess.run(
                ["/usr/bin/openssl", "dgst", "-sha256", "-verify", f"/dev/fd/{public_fd}",
                 "-signature", f"/dev/fd/{sig_fd}"], input=f"{header}.{payload}".encode(),
                pass_fds=(public_fd, sig_fd), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                env=env, timeout=10, check=True,
            )
        finally:
            os.close(public_fd)
            os.close(sig_fd)
        self.assertIn(b"Verified OK", verified.stdout)
