"""Состояние GitHub моделируем без сети и ключей."""

from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import release as r
from local_config import Failure


TIP = "a" * 40
ROOT = "/repos/saksonovdev/ai-toolchain"


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.api = Mock(repo=ROOT[7:], repo_id=1483171763, owner_id=226251363)
        self.api.get.side_effect = self.get
        self.api.pages.side_effect = self.pages
        self.api.send.side_effect = self.send
        self.tags, self.releases, self.comments, self.queue = [], [], [], []
        self.data = {"sha": TIP, "checks": dict.fromkeys(r.CHECKS, "PASS: проверено"),
                     "limitations": "нет"}
        self.runs = {"total_count": 1, "check_runs": [
            {"head_sha": TIP, "name": "lint", "app": {"id": 15368},
             "status": "completed", "conclusion": "success"}]}
        for name, value in {
            "clean_main": Mock(return_value=TIP),
            "history": lambda *args: ["false"] if args[0] == "rev-parse" else [TIP],
            "editorial": Mock(return_value={"pending_pages": []}),
            "GitHub": Mock(return_value=Mock(call=Mock(return_value=self.runs))),
        }.items():
            override = patch.object(r, name, value)
            override.start()
            self.addCleanup(override.stop)
        prepared = r.run(self.api, "release-prepare", self.data)
        self.data["approval"] = prepared["approval"]
        self.comments.append({"user": {"id": self.api.owner_id, "type": "User"},
                              "body": prepared["approval"], "created_at": "t", "updated_at": "t"})

    def get(self, path):
        if path == ROOT + "/issues/11":
            return {"number": 11, "comments": len(self.comments), "labels": [], "updated_at": "t",
                    "state": "closed", "state_reason": "completed"}
        self.assertEqual(path, ROOT + "/branches/main")
        return {"commit": {"sha": TIP}, "protected": True,
                "protection": {"required_status_checks": {"checks": [
                    {"context": "lint", "app_id": 15368}, {"context": "code-review", "app_id": 2}]}}}

    def pages(self, path):
        return {"/issues": self.queue, "/tags": self.tags, "/releases": self.releases,
                "/issues/11/comments": self.comments}[path[len(ROOT):].split("?")[0]]

    def send(self, method, path, body, expected):
        self.assertEqual((method, expected), ("POST", 201))
        if path == ROOT + "/git/refs":
            self.tags.append({"name": r.TAG, "commit": {"sha": TIP}})
            return {"ref": body["ref"], "object": {"sha": TIP}}
        self.assertEqual(path, ROOT + "/releases")
        self.releases.append(dict(body, published_at="2026-12-21T12:00:00Z"))
        return body

    def publish(self):
        return r.run(self.api, "release-publish", self.data)

    def test_repeat(self):
        self.assertEqual(self.publish(), {"published": r.TAG, "sha": TIP})
        self.publish()
        self.assertEqual(self.api.send.call_count, 2)

    def test_interrupted_after_tag(self):
        def interrupt(*args):
            self.send(*args)
            raise Failure("Нет ответа")
        self.api.send.side_effect = interrupt
        self.assertRaises(Failure, self.publish)
        self.api.send.side_effect = self.send
        self.publish()
        self.assertEqual(len(self.tags), 1)

    def test_missing_release_after_post(self):
        self.tags.append({"name": r.TAG, "commit": {"sha": TIP}})
        self.api.send.side_effect = lambda *args: {"tag_name": r.TAG}
        self.assertRaises(Failure, self.publish)
        self.api.send.assert_called_once()

    def test_revoke_after_tag(self):
        def revoke(*args):
            self.comments.clear()
            return self.send(*args)
        self.api.send.side_effect = revoke
        self.assertRaises(Failure, self.publish)
        self.assertFalse(self.releases)

    def test_wrong_owner(self):
        self.comments[0]["user"]["id"] += 1
        self.assertRaises(Failure, self.publish)
        self.api.send.assert_not_called()

    def test_conflict(self):
        self.tags.append({"name": r.TAG, "commit": {"sha": "b" * 40}})
        self.assertRaises(Failure, self.publish)
        self.api.send.assert_not_called()

    def test_red_or_incomplete_ci(self):
        self.runs["check_runs"][0]["conclusion"] = "failure"
        self.assertRaises(Failure, self.publish)
        self.runs["total_count"] = 2
        self.assertRaises(Failure, self.publish)
        self.api.send.assert_not_called()

    def test_stale_evidence(self):
        self.data["sha"] = "c" * 40
        self.assertRaises(Failure, self.publish)
        self.data["sha"] = TIP
        del self.data["checks"]["mobile"]
        self.assertRaises(Failure, self.publish)
        self.api.send.assert_not_called()

    def test_open_dependencies(self):
        self.queue.append({"number": 14, "state": "open", "title": "Редактура"})
        report = r.run(self.api, "release-check", {})
        self.assertTrue(report["tracking"])
        self.assertIn("Сверьте результат #14", report["blockers"])
        self.api.send.assert_not_called()

    def test_semver(self):
        self.assertEqual(r.bump((1, 2, 3), ["fix", "feature"]), (1, 3, 0))
        self.assertEqual(r.bump((1, 2, 3), ["feature", "breaking"]), (2, 0, 0))
        self.assertEqual(r.bump((0, 2, 3), ["breaking"]), (0, 3, 0))
