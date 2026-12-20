import base64
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "scripts"), *sys.path]):
    import gh_git
    import gh_issues


class GitWorkflow(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.remote = self.root / "remote.git"
        checkout = self.root / "work"
        checkout.mkdir()
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(checkout)
        env = patch.dict(os.environ, {
            "PATH": f"{self.root}:/usr/bin:/bin", "HOME": str(self.root),
            "SKIP": "gitleaks-staged", "GIT_AUTHOR_NAME": "Not the bot",
        }, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.git("init", "--template=", "-b", "main")
        Path(".gitignore").write_text("/.local/\n")
        self.git("init", "--bare", "--template=", "-b", "main", str(self.remote))
        self.git("config", "user.name", "Human")
        self.git("config", "user.email", "human@example.org")
        self.git("commit", "--allow-empty", "-m", "base")
        self.main = self.git("rev-parse", "HEAD")
        self.git("switch", "-c", "ai/test")
        self.api = SimpleNamespace(
            repo="example/work", repo_id=42, token=None, pages=Mock(return_value=[]),
            bots={"develop": {"id": 1234, "login": "example-dev[bot]"}},
            get=Mock(return_value={"ref": "refs/heads/main", "object": {
                "type": "commit", "sha": self.main,
            }}),
        )
        self.task = self.root / "task"
        self.hook = Path(".git/hooks/pre-commit")
        self.hook.parent.mkdir(exist_ok=True)
        self.script(self.task, 'test "$*" = gitleaks:scan-staged\ntouch .git/scanned')
        self.script(self.hook, 'test -z "${SKIP-}"\ntest -f .git/scanned\ntouch .git/checked')
        self.auth = Mock(return_value={"number": 1})
        auth = patch.object(gh_issues, "authorize", self.auth)
        auth.start()
        self.addCleanup(auth.stop)

    @staticmethod
    def script(path, body):
        path.write_text("#!/bin/sh\nset -eu\n" + body + "\n")
        path.chmod(0o700)

    @staticmethod
    def git(*args):
        return subprocess.run(
            ["/usr/bin/git", *args], env={**gh_git.ENV, "GIT_ALLOW_PROTOCOL": "file"},
            check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        ).stdout.strip()

    def stage(self, content="one"):
        Path("file").write_text(content)
        self.git("add", "file")
        return {"tree": self.git("write-tree"), "message": "Тест", "cleared": True}

    def commit(self, content):
        self.api.token = None
        return gh_git.run(self.api, "commit", self.stage(content))["sha"]

    def test_commit_offline(self):
        data = self.stage()
        result = gh_git.run(self.api, "commit", data)
        self.assertEqual(result, {"sha": self.git("rev-parse", "HEAD"), "tree": data["tree"]})
        self.assertTrue(Path(".git/checked").exists())
        ident = "example-dev[bot] <1234+example-dev[bot]@users.noreply.github.com>"
        self.assertEqual(self.git("log", "-1", "--format=%an <%ae>%n%cn <%ce>%n%s"),
                         f"{ident}\n{ident}\nТест")
        self.assertEqual(self.git("config", "user.name"), "Human")
        self.api.get.assert_not_called()

    def test_commit_refusals(self):
        data = self.stage()
        for changes in ({"cleared": 1}, {"tree": "a" * 40}, {"message": " "}):
            with self.assertRaises(gh_git.Failure):
                gh_git.run(self.api, "commit", {**data, **changes})
        self.api.token = "synthetic"
        with self.assertRaises(gh_git.Failure):
            gh_git.run(self.api, "commit", data)
        self.api.token = None
        self.hook.unlink()
        with self.assertRaises(gh_git.Failure):
            gh_git.run(self.api, "commit", data)
        self.script(self.hook, "exit 0")
        self.script(self.task, "exit 3")
        with self.assertRaises(gh_git.Failure):
            gh_git.run(self.api, "commit", data)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.main)

    def test_hook_cannot_fail_or_change_tree(self):
        data = self.stage()
        for script in ("exit 1", "echo extra >extra\ngit add extra"):
            self.script(self.hook, script)
            with self.assertRaises(gh_git.Failure):
                gh_git.run(self.api, "commit", data)
            self.assertEqual(self.git("rev-parse", "HEAD"), self.main)

    def push(self, sha, expected=None, **changes):
        self.api.token = "synthetic-test-value"
        data = {
            "issue": 1, "source": "chat", "snapshot": "a" * 64, "cleared": True,
            "sha": sha, "branch": "ai/test", "expected": expected, **changes,
        }
        run = subprocess.run

        def local_only(args, **kwargs):
            env = kwargs["env"]
            secret = base64.b64encode(f"x-access-token:{self.api.token}".encode()).decode()
            for value in (self.api.token, secret):
                self.assertNotIn(value, str(args))
            if "push" in args:
                self.auth.assert_called_once_with(self.api, data)
                self.assertEqual(args[-2], "https://github.com/example/work.git")
                self.assertEqual(args[-1], f"{sha}:refs/heads/ai/test")
                self.assertIn(f"--force-with-lease=refs/heads/ai/test:{expected or ''}", args)
                self.assertEqual(env["GIT_CONFIG_VALUE_0"], f"Authorization: Basic {secret}")
                self.assertEqual(env["GIT_ALLOW_PROTOCOL"], "https")
                self.assertIn("http.followRedirects=false", args)
                self.assertIn("credential.helper=", args)
                self.assertNotEqual(Path(kwargs["cwd"]).resolve(), Path.cwd())
                args[-2] = str(self.remote)
            else:
                self.assertNotIn(secret, str(env))
            kwargs["env"] = {**env, "GIT_ALLOW_PROTOCOL": "file"}
            return run(args, **kwargs)

        self.auth.reset_mock()
        with patch.object(subprocess, "run", local_only):
            return gh_git.run(self.api, "push", data)

    def test_only_leased_branch_and_isolated_transport(self):
        first = self.commit("one")
        self.git("tag", "-a", "extra", "-m", "extra")
        self.git("config", "push.followTags", "true")
        self.git("config", "push.pushOption", "unexpected")
        self.git("config", "url.file:///nonexistent.insteadOf", str(self.remote))
        self.script(Path(".git/hooks/pre-push"), "touch .git/exposed\nexit 1")
        with patch.dict(os.environ, {
            "GIT_TRACE_CURL": "1", "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "push.pushOption", "GIT_CONFIG_VALUE_0": "unexpected",
        }):
            self.assertEqual(self.push(first), {"branch": "ai/test", "sha": first})
        self.assertFalse(Path(".git/exposed").exists())
        self.git("switch", "-C", "ai/test", self.main)
        second = self.commit("two")
        with self.assertRaises(gh_git.Failure):
            self.push(second)
        self.push(second, first)
        third = self.commit("three")
        with self.assertRaises(gh_git.Failure):
            self.push(third, first)
        self.push(third, second)
        self.assertEqual(self.git("-C", str(self.remote), "show-ref"), f"{third} refs/heads/ai/test")

    def test_foreign_history_on_either_side(self):
        foreign = self.git("commit-tree", self.git("write-tree"), "-p", self.main, "-m", "foreign")
        self.git("switch", "-C", "ai/test", foreign)
        mixed = self.commit("one")
        with self.assertRaises(gh_git.Failure):
            self.push(mixed)
        self.auth.assert_not_called()
        self.git("switch", "-C", "ai/test", self.main)
        own = self.commit("two")
        self.git("replace", foreign, own)
        for remote in (foreign, mixed, self.main, "f" * 40):
            with self.assertRaises(gh_git.Failure):
                self.push(own, remote)
            self.auth.assert_not_called()

    def test_open_pull_requires_number_and_ownership(self):
        first = self.commit("one")
        self.push(first)
        second = self.commit("two")
        repo = {"id": 42, "full_name": "Example/Work"}
        pr = {
            "number": 11, "state": "open", "merged": False,
            "user": {"id": 7, "login": "someone"},
            "head": {"repo": repo, "ref": "ai/test", "sha": first},
            "base": {"repo": repo, "ref": "main"},
        }
        self.api.pages.return_value = [pr]
        main = self.api.get.return_value
        self.api.get.side_effect = lambda path: pr if path.endswith("/pulls/11") else main
        for extra in ({}, {"pr": 11}):
            with self.assertRaises(gh_git.Failure):
                self.push(second, first, **extra)
            self.auth.assert_not_called()
        pr["user"] = self.api.bots["develop"]
        pr["body"] = "Closes #99"
        with self.assertRaises(gh_git.Failure):
            self.push(second, first, pr=11)
        self.auth.assert_not_called()
        pr["body"] = "Closes #1"
        links = {"nodes": [], "totalCount": 0, "pageInfo": {"hasNextPage": False}}
        self.api.send = Mock(return_value={"data": {"repository": {
            "issue": {"closedByPullRequestsReferences": links}}}})
        with self.assertRaises(gh_git.Failure):
            self.push(second, first, pr=11)
        self.auth.assert_not_called()
        links.update(nodes=[{"number": 11, "repository": {"databaseId": 42}}], totalCount=1)
        self.push(second, first, pr=11)

    def test_deleted_branch_cannot_be_recreated_for_another_issue(self):
        first = self.commit("one")
        self.push(first)
        self.git("-C", str(self.remote), "update-ref", "-d", "refs/heads/ai/test", first)
        for issue in (99, 1):
            with self.assertRaisesRegex(gh_git.Failure, "уже публиковалась"):
                self.push(first, None, issue=issue)
            self.auth.assert_not_called()
        self.assertEqual(self.git("-C", str(self.remote), "for-each-ref"), "")
        gh_git.gh_history.verify(self.api, "ai/test", [first], published=first, issue=1)

    def test_bot_metadata_is_not_proof_of_ownership(self):
        first = self.commit("one")
        self.push(first)
        name, email = gh_git._identity(self.api)
        self.git("config", "user.name", name)
        self.git("config", "user.email", email)
        foreign = self.git("commit-tree", self.git("write-tree"), "-p", first, "-m", "other")
        self.git("switch", "-C", "ai/test", foreign)
        with self.assertRaises(gh_git.Failure):
            self.push(foreign, first)
        self.git("switch", "-C", "ai/test", first)
        second = self.commit("two")
        for expected, issue in ((foreign, 1), (first, 99)):
            with self.assertRaises(gh_git.Failure):
                self.push(second, expected, issue=issue)
        self.assertEqual(self.git("-C", str(self.remote), "rev-parse", "refs/heads/ai/test"), first)

    def test_invalid_ref_or_authorization(self):
        sha = self.commit("one")
        for branch in ("main", "refs/tags/x", "ai/a:main", "ai/a..b", "ai/other", "ai/*", "ai/x.lock"):
            with self.assertRaises(gh_git.Failure):
                self.push(sha, branch=branch)
        for value in ("", "HEAD", "0" * 40, False):
            with self.assertRaises(gh_git.Failure):
                self.push(sha, value)
        with self.assertRaises(gh_git.Failure):
            self.push(self.main)
        self.auth.assert_not_called()
        self.auth.side_effect = gh_git.Failure("paused")
        with self.assertRaisesRegex(gh_git.Failure, "paused"):
            self.push(sha)
        self.assertEqual(self.git("-C", str(self.remote), "for-each-ref"), "")
