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
            "editorial": Mock(return_value={"pending_pages": [], "pending_plan": [], "pending_notes": []}),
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
        if path == ROOT + f"/commits/{TIP}/check-runs?per_page=100":
            return self.runs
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

    def test_tracking_after_main_moves(self):
        self.publish()
        with patch.object(r, "clean_main", return_value="b" * 40), \
                patch.object(r, "ci", return_value=True), \
                patch.object(self.api, "get", return_value={"commit": {"sha": "b" * 40}, "protected": True}):
            self.assertFalse(r.run(self.api, "release-check", {})["tracking"])
            self.assertEqual(self.publish()["sha"], TIP)
            for key in ("body", "name", "target_commitish"):
                original = self.releases[0].pop(key)
                self.assertTrue(r.run(self.api, "release-check", {})["tracking"])
                self.releases[0][key] = "другой текст"
                self.assertTrue(r.run(self.api, "release-check", {})["tracking"])
                self.releases[0][key] = original
        self.assertEqual(self.api.send.call_count, 2)

    def test_other_release_before_either_write(self):
        self.tags.append({"name": "v0.2.0", "commit": {"sha": "b" * 40}})
        self.releases.append({"tag_name": "v0.2.0", "draft": False, "prerelease": False,
                              "published_at": "2026-12-21T12:00:00Z"})
        self.data.update(changes={TIP: "feature"}, effect="Новый сценарий")
        self.assertRaises(Failure, self.publish)
        self.tags.append({"name": r.TAG, "commit": {"sha": TIP}})
        self.assertRaises(Failure, self.publish)
        self.api.send.assert_not_called()

    def test_new_work_blocks_publication(self):
        for key in ("pending_notes", "pending_plan"):
            r.editorial.return_value[key] = ["H4"]
            self.assertRaises(Failure, self.publish)
            r.editorial.return_value[key] = []
        self.api.send.assert_not_called()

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


class EditorialTests(unittest.TestCase):
    def test_classification(self):
        pages = "\n".join(f"| {i} | текст | 🟢 Принято |" for i in range(1, 34))
        notes = "\n".join(f"| A{i} | Высокий |" for i in range(1, 11))
        notes += ("\n**A1–A10, H1 и H2 — исправлены.**\n| H1 | глава |\n| H2 | глава |\n"
                  "| H3 | модели |\n| H4 | Высокий |\n| A11 | Необязательно |")
        plan = "Решение владельца: `v0.1.0`\n- [ ] Проверить переход\n## Далее"
        with patch.object(Path, "read_text", side_effect=[pages, plan, notes]):
            report = r.editorial()
        self.assertEqual(report["pending_pages"], [])
        self.assertEqual(report["pending_notes"], ["H4"])
        self.assertEqual(report["optional"], ["A11", "H3"])
        self.assertEqual(report["pending_plan"], ["Проверить переход"])
