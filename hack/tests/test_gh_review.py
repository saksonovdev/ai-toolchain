from copy import deepcopy
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
try:
    import gh_api
    import gh_pr
    import gh_review
    import local_config
    from local_config import Failure
finally:
    sys.path.pop(0)


HEAD, BASE = "a" * 40, "b" * 40
ROOT = "/repos/example/work"
PR = ROOT + "/pulls/3"
RUNS = ROOT + "/check-runs"
REVIEWS = PR + "/reviews"
DATA = dict(pr=3, independent=True, cleared=True, event="APPROVE", sha=HEAD, base_sha=BASE, body="Итог")


class Fixture:
    repo, repo_id, review_app_id = "example/work", 11, 21
    bots = {"code-review": dict(id=13, login="check[bot]")}

    def __init__(self):
        repo = dict(id=self.repo_id, full_name=self.repo)
        self.pr = dict(number=3, state="open", merged=False, user=dict(id=12),
                       head=dict(sha=HEAD, repo=repo), base=dict(sha=BASE, ref="main", repo=repo))
        self.runs, self.reviews, self.writes = [], [], []
        self.reject = self.lose = None
        self.main_sha = BASE

    def get(self, path):
        if path == ROOT + "/branches/main":
            return dict(name="main", protected=True, commit=dict(sha=self.main_sha))
        if path == PR:
            return deepcopy(self.pr)
        if path == ROOT + f"/commits/{HEAD}/check-runs?filter=all&per_page=100":
            return dict(total_count=len(self.runs), check_runs=deepcopy(self.runs))
        for prefix, items in ((RUNS, self.runs), (REVIEWS, self.reviews)):
            for item in items:
                if path == f"{prefix}/{item['id']}":
                    return deepcopy(item)
        raise AssertionError(path)

    def pages(self, path):
        if path != REVIEWS:
            raise AssertionError(path)
        return deepcopy(self.reviews)

    def send(self, method, path, payload, expected=200):
        self.writes.append((method, path))
        if self.reject == path:
            raise gh_api.Rejected()
        if (method, path, expected) == ("POST", RUNS, 201):
            result = dict(payload, id=100 + len(self.runs), app=dict(id=self.review_app_id), conclusion=None)
            self.runs.append(result)
        elif (method, path, expected) == ("POST", REVIEWS, 200):
            result = dict(id=200 + len(self.reviews), commit_id=payload["commit_id"], body=payload["body"],
                          state=gh_review.STATES[payload["event"]], user=self.bots["code-review"])
            self.reviews.append(result)
        elif (method, path, expected) == ("PATCH", f"{RUNS}/{self.runs[-1]['id']}", 200):
            result = self.runs[-1]
            result.update(payload)
        else:
            raise AssertionError((method, path, expected))
        if self.lose == path:
            raise Failure("Нет ответа")
        return deepcopy(result)


class TestReview(unittest.TestCase):
    def setUp(self):
        self.api = Fixture()
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(directory.name)
        checkout = patch.object(local_config, "require_checkout")
        checkout.start()
        self.addCleanup(checkout.stop)

    def publish(self, **kwargs):
        return gh_pr.run(self.api, "review", dict(DATA, **kwargs))

    def verify(self, base=BASE, run=None, review=None):
        with gh_review.locked(self.api) as journal:
            gh_review.verify(self.api, DATA, base, journal, run or self.api.runs[-1],
                             review or self.api.reviews[-1])

    def status(self):
        with gh_review.locked(self.api) as journal:
            return journal.latest(3)["status"]

    def test_stale_snapshot_cannot_approve(self):
        self.api.main_sha = "c" * 40
        self.assertRaises(Failure, self.publish)
        self.assertFalse(self.api.writes)

    def test_main_advances_during_approval(self):
        for sequence in ([BASE, HEAD], [BASE, BASE, HEAD]):
            with patch("agent_workflows.protected_main", side_effect=sequence):
                self.assertRaises(Failure, self.publish)
            self.assertEqual(self.api.runs[-1]["conclusion"], "failure")
        self.assertEqual(len(self.api.reviews), 1)

    def test_lost_approval_on_old_snapshot(self):
        self.api.lose = REVIEWS
        self.assertRaises(Failure, self.publish)
        self.api.main_sha = "c" * 40
        with gh_review.locked(self.api) as journal:
            gh_review.recover(self.api, journal, journal.latest(3), self.api.pr, workspace=True)
        self.assertEqual(self.status(), "failure")
        self.assertEqual(self.api.runs[-1]["conclusion"], "failure")

    def test_same_sha_new_approval(self):
        for event in ("COMMENT", "REQUEST_CHANGES", "APPROVE"):
            self.publish(event=event)
            if event != "APPROVE":
                self.assertEqual(self.api.runs[-1]["conclusion"], "failure")
                self.assertRaises(Failure, self.verify)
        self.verify()
        self.assertEqual(len({r["external_id"] for r in self.api.runs}), 3)
        self.assertRaises(Failure, self.verify, run=self.api.runs[0])

    def test_binding_and_reread(self):
        self.publish()
        self.assertRaises(Failure, self.verify, base=HEAD)
        for bad in (dict(id=99), dict(app=dict(id=99)), dict(name="lint"), dict(head_sha=BASE),
                    dict(status="queued"), dict(conclusion="failure"), dict(external_id="other")):
            self.assertRaises(Failure, self.verify, run=dict(self.api.runs[-1], **bad))
        previous = deepcopy(self.api.reviews[-1])
        for bad in (dict(id=99), dict(body=""), dict(commit_id=BASE), dict(state="DISMISSED")):
            self.assertRaises(Failure, self.verify, review=dict(previous, **bad))
        self.api.reviews[-1]["state"] = "DISMISSED"
        self.assertRaises(Failure, self.verify, review=previous)

    def test_lock_excludes_review_and_merge(self):
        with gh_review.locked(self.api):
            for command in ("review", "merge"):
                with self.assertRaisesRegex(Failure, "другом процессе"):
                    gh_pr.run(self.api, command, dict(DATA, issue=2))
        self.assertFalse(self.api.writes)

    def test_local_failure_before_first_post(self):
        with patch.object(local_config.Pending, "install", side_effect=Failure):
            self.assertRaises(Failure, self.publish)
        self.assertFalse(self.api.writes)

    def test_confirmed_rejection(self):
        self.publish()
        for path in (RUNS, REVIEWS):
            self.api.reject = path
            self.assertRaises(gh_api.Rejected, self.publish)
            self.assertRaises(Failure, self.verify)
        self.api.reject = None
        self.publish()
        self.verify()

    def test_unknown_creation_without_match(self):
        self.publish()
        with patch.object(self.api, "send", side_effect=Failure):
            self.assertRaises(Failure, self.publish)
        self.assertRaises(Failure, self.publish)
        self.assertEqual(self.status(), "rejected")
        self.assertEqual(len(self.api.writes), 3)
        self.publish()
        self.verify()

    def test_pending_with_review_marker_stays_unresolved(self):
        row = dict(pr=3, head=HEAD, base=BASE, event="APPROVE",
                   attempt="d" * 32, status="pending")
        with gh_review.locked(self.api) as journal:
            journal.save(row)
        self.api.reviews.append({
            "id": 301, "commit_id": HEAD, "state": "APPROVED",
            "body": "Итог\n\n" + gh_review.marker(row),
            "user": self.api.bots["code-review"],
        })
        self.assertRaises(Failure, self.publish)
        self.assertEqual(self.status(), "pending")

    def test_lost_creation(self):
        self.api.lose = RUNS
        self.assertRaises(Failure, self.publish)
        self.assertEqual(self.status(), "pending")
        self.api.runs.append(deepcopy(self.api.runs[0]))
        self.assertRaises(Failure, self.publish)
        self.assertEqual(len(self.api.writes), 1)
        self.api.runs.pop()
        self.assertRaises(Failure, self.publish)
        self.assertEqual(self.status(), "failure")
        self.assertFalse(self.api.reviews)
        self.api.lose = None
        self.publish()
        self.verify()

    def test_lost_review(self):
        self.api.lose = REVIEWS
        self.assertRaises(Failure, self.publish)
        self.assertRaises(Failure, self.publish)
        self.assertEqual(self.status(), "failure")
        self.assertEqual(len(self.api.reviews), 1)
        self.assertEqual(self.api.runs[0]["conclusion"], "failure")

    def test_recover_copied_review_marker(self):
        self.api.lose = REVIEWS
        self.assertRaises(Failure, self.publish)
        original = self.api.reviews[0]
        self.api.reviews.append(dict(original, id=201, user=dict(id=14, login="other")))
        self.api.reviews.append(dict(original, id=202))
        self.assertRaises(Failure, self.publish)
        self.assertEqual(self.status(), "pending")
        self.assertEqual(len(self.api.writes), 2)
        self.api.reviews.pop()
        self.assertRaises(Failure, self.publish)
        self.assertEqual(self.status(), "failure")
        with gh_review.locked(self.api) as journal:
            self.assertEqual(journal.latest(3)["review_id"], original["id"])
        self.assertEqual(self.api.writes[2:], [("PATCH", RUNS + "/100")])

    def test_recover_copied_external_id(self):
        self.api.lose = RUNS
        self.assertRaises(Failure, self.publish)
        original = self.api.runs[0]
        self.api.runs.insert(0, dict(original, id=101, app=dict(id=22)))
        self.api.runs.insert(0, dict(original, id=102))
        self.assertRaises(Failure, self.publish)
        self.assertEqual(self.status(), "pending")
        self.assertEqual(len(self.api.writes), 1)
        self.api.runs.pop(0)
        self.assertRaises(Failure, self.publish)
        self.assertEqual(self.status(), "failure")
        self.assertEqual(self.api.writes[1:], [("PATCH", RUNS + "/100")])

    def test_lost_completion(self):
        self.api.lose = RUNS + "/100"
        self.assertRaises(Failure, self.publish)
        self.assertRaises(Failure, self.verify)
        self.assertRaises(Failure, self.publish)
        self.verify()
        self.assertEqual(len(self.api.writes), 3)

    def test_changed_base(self):
        self.assertRaises(Failure, self.publish, base_sha=None)
        self.assertRaises(Failure, self.publish, base_sha=HEAD)
        self.assertFalse(self.api.writes)
        changed = deepcopy(self.api.pr)
        changed["base"]["sha"] = "c" * 40
        with patch.object(gh_review, "pull", side_effect=[self.api.pr, changed]):
            self.assertRaises(Failure, self.publish)
        self.assertEqual(self.status(), "pending")
        self.assertIsNone(self.api.runs[0]["conclusion"])

    def test_dismissed_during_recovery(self):
        self.api.lose = RUNS + "/100"
        self.assertRaises(Failure, self.publish)
        self.api.reviews[-1]["state"] = "DISMISSED"
        self.assertRaises(Failure, self.publish)
        self.assertEqual(self.status(), "stale")
        self.assertRaises(Failure, self.verify)
        self.publish()
        self.verify()

    def test_unknown_patch_never_repeated(self):
        def interrupt(method, path, payload, expected=200):
            if method == "PATCH":
                raise Failure()
            return Fixture.send(self.api, method, path, payload, expected)

        with patch.object(self.api, "send", side_effect=interrupt):
            self.assertRaises(Failure, self.publish)
        self.assertRaises(Failure, self.publish)
        self.assertEqual(self.status(), "pending")
        self.assertEqual(len(self.api.writes), 2)

    def test_refused_completion_finishes_once(self):
        """Проверка прав отказала до PATCH: после сверки один PATCH без второго отзыва."""
        send = self.api.send
        refusals = []

        def guard():
            # Отказ только при первом завершении, когда отзыв уже опубликован.
            if len(self.api.writes) == 2 and not refusals:
                refusals.append(True)
                raise Failure("Указания изменились до PATCH")

        def guarded(method, path, payload, expected=200):
            self.api.before_write()
            return send(method, path, payload, expected)

        self.api.before_write, self.api.send = guard, guarded
        self.assertRaisesRegex(Failure, "до PATCH", self.publish)
        self.assertIs(self.api.before_write, guard)
        self.assertEqual(self.status(), "finishing")
        self.assertEqual((len(self.api.runs), len(self.api.reviews), len(self.api.writes)),
                         (1, 1, 2))
        self.assertEqual((self.api.runs[0]["status"], self.api.runs[0]["conclusion"]),
                         ("in_progress", None))
        with gh_review.locked(self.api) as journal:
            self.assertEqual(journal.latest(3)["conclusion"], "success")
            self.api.main_sha = "c" * 40
            gh_review.recover(self.api, journal, journal.latest(3), self.api.pr, workspace=True)
        self.assertIs(self.api.before_write, guard)
        # База ушла до сверки: подтверждаем только failure, но проверка не остаётся in_progress.
        self.assertEqual(self.status(), "failure")
        self.assertEqual(self.api.writes[2:], [("PATCH", RUNS + "/100")])
        self.assertEqual((len(self.api.runs), len(self.api.reviews)), (1, 1))
        self.assertEqual(self.api.runs[0]["conclusion"], "failure")
        self.assertRaises(Failure, self.verify)

    def test_refused_completion_recovers_success_on_same_base(self):
        send = self.api.send
        refusals = []

        def guard():
            if len(self.api.writes) == 2 and not refusals:
                refusals.append(True)
                raise Failure("Указания изменились до PATCH")

        def guarded(method, path, payload, expected=200):
            self.api.before_write()
            return send(method, path, payload, expected)

        self.api.before_write, self.api.send = guard, guarded
        self.assertRaisesRegex(Failure, "до PATCH", self.publish)
        with gh_review.locked(self.api) as journal:
            gh_review.recover(self.api, journal, journal.latest(3), self.api.pr, workspace=True)
        self.assertIs(self.api.before_write, guard)
        self.assertEqual(self.status(), "success")
        self.assertEqual(self.api.writes[2:], [("PATCH", RUNS + "/100")])
        self.assertEqual((len(self.api.runs), len(self.api.reviews)), (1, 1))
        self.verify()

    def test_refused_completion_waits_for_human_changes_requested(self):
        """Чужое требование исправлений останавливает сверку до PATCH."""
        send = self.api.send
        refusals = []

        def guard():
            if len(self.api.writes) == 2 and not refusals:
                refusals.append(True)
                raise Failure("Указания изменились до PATCH")

        def guarded(method, path, payload, expected=200):
            self.api.before_write()
            return send(method, path, payload, expected)

        self.api.before_write, self.api.send = guard, guarded
        self.assertRaisesRegex(Failure, "до PATCH", self.publish)
        human = dict(id=99, login="owner", type="User")
        self.api.reviews.append(dict(id=300, commit_id=HEAD, state="CHANGES_REQUESTED",
                                     user=human, body="Переделай"))
        with gh_review.locked(self.api) as journal:
            self.assertRaisesRegex(Failure, "Устраните замечания", gh_review.recover,
                                    self.api, journal, journal.latest(3), self.api.pr, workspace=True)
            self.assertEqual(journal.latest(3)["status"], "finishing")
        self.assertIs(self.api.before_write, guard)
        self.assertEqual(len(self.api.writes), 2)
        self.assertEqual(self.api.runs[0]["status"], "in_progress")
        # Участник снял требование: сверка завершает проверку один раз.
        self.api.reviews.append(dict(id=301, commit_id=HEAD, state="APPROVED", user=human, body="Ок"))
        with gh_review.locked(self.api) as journal:
            gh_review.recover(self.api, journal, journal.latest(3), self.api.pr, workspace=True)
        self.assertEqual(self.status(), "success")
        self.assertEqual(self.api.writes[2:], [("PATCH", RUNS + "/100")])
        self.assertEqual((len(self.api.runs), len(self.api.reviews)), (1, 3))

    def check_stale_review_with_changes_requested(self):
        self.api.reviews.append(dict(id=300, commit_id=HEAD, state="CHANGES_REQUESTED",
                                     user=dict(id=99, login="owner", type="User"), body="Переделай"))
        with gh_review.locked(self.api) as journal:
            gh_review.recover(self.api, journal, journal.latest(3), self.api.pr, workspace=True)
        self.assertEqual(self.status(), "failure")
        self.assertEqual(self.api.writes[2:], [("PATCH", RUNS + "/100")])
        self.assertEqual(self.api.runs[0]["conclusion"], "failure")
        self.assertEqual((len(self.api.runs), len(self.api.reviews)), (1, 2))

    def test_changed_base_with_changes_requested_finishes_failure(self):
        self.refused()
        self.api.main_sha = "c" * 40
        self.check_stale_review_with_changes_requested()

    def test_changed_head_with_changes_requested_finishes_failure(self):
        self.refused()
        self.api.pr["head"]["sha"] = "c" * 40
        self.check_stale_review_with_changes_requested()

    def test_old_journal_in_progress_never_repeats_patch(self):
        """Старый журнал: итог сохранён, PATCH не подтверждён. Повтор запрещён."""
        self.api.lose = RUNS + "/100"
        self.assertRaises(Failure, self.publish)
        # GitHub не получил PATCH: запуск всё ещё выполняется.
        self.api.runs[0].update(status="in_progress", conclusion=None)
        with gh_review.locked(self.api) as journal:
            row = journal.latest(3)
            self.assertEqual((row["status"], row["conclusion"]), ("pending", "success"))
            self.assertRaisesRegex(Failure, "Не совпадают запуск", gh_review.recover,
                                    self.api, journal, row, self.api.pr, workspace=True)
            self.assertEqual(journal.latest(3)["status"], "pending")
        self.assertEqual(len(self.api.writes), 3)
        # GitHub подтвердил итог: только сверяем его, без PATCH.
        self.api.runs[0].update(status="completed", conclusion="success")
        with gh_review.locked(self.api) as journal:
            gh_review.recover(self.api, journal, journal.latest(3), self.api.pr, workspace=True)
        self.assertEqual(self.status(), "success")
        self.assertEqual(len(self.api.writes), 3)
        self.assertEqual(len(self.api.reviews), 1)
        self.verify()

    def test_finishing_requires_prepared_conclusion(self):
        self.publish()
        path = Path(".local/config/github-review-11/manifest.json")
        data = json.loads(path.read_text(encoding="utf-8"))
        del data["attempts"]["3"]["conclusion"]
        data["attempts"]["3"]["status"] = "finishing"
        path.write_text(json.dumps(data), encoding="utf-8")
        self.assertRaises(Failure, self.status)
        data["attempts"]["3"]["conclusion"] = "success"
        path.write_text(json.dumps(data), encoding="utf-8")
        self.assertEqual(self.status(), "finishing")

    def refused(self):
        """Проверка прав отказывает один раз перед PATCH после публикации отзыва."""
        send = self.api.send
        refusals = []

        def guard():
            if len(self.api.writes) == 2 and not refusals:
                refusals.append(True)
                raise Failure("Указания изменились до PATCH")

        def guarded(method, path, payload, expected=200):
            self.api.before_write()
            return send(method, path, payload, expected)

        self.api.before_write, self.api.send = guard, guarded
        self.assertRaisesRegex(Failure, "до PATCH", self.publish)
        self.assertEqual(self.status(), "finishing")

    def test_finishing_requires_running_check(self):
        """Подготовленный итог завершаем только пока запуск выполняется."""
        self.refused()
        self.api.runs[0].update(status="completed", conclusion="success")
        with gh_review.locked(self.api) as journal:
            self.assertEqual(journal.latest(3)["conclusion"], "success")
            self.assertRaisesRegex(Failure, "Не совпадают запуск", gh_review.recover,
                                    self.api, journal, journal.latest(3), self.api.pr, workspace=True)
            self.assertEqual(journal.latest(3)["status"], "finishing")
        self.assertEqual(len(self.api.writes), 2)

    def test_publish_recovers_finishing_without_second_review(self):
        """Вне дерева задачи подготовленный итог завершается только failure."""
        self.refused()
        del self.api.send
        self.api.before_write = None
        self.assertRaisesRegex(Failure, "Предыдущая попытка сверена", self.publish)
        self.assertEqual(self.status(), "failure")
        self.assertEqual(self.api.writes[2:], [("PATCH", RUNS + "/100")])
        self.assertEqual((len(self.api.runs), len(self.api.reviews)), (1, 1))
        self.assertEqual(self.api.runs[0]["conclusion"], "failure")

    def test_missing_or_damaged_journal(self):
        self.publish()
        path = Path(".local/config/github-review-11/manifest.json")
        path.write_text("{", encoding="utf-8")
        self.assertRaises(Failure, self.verify)
        self.assertRaises(Failure, self.publish)
        path.unlink()
        self.assertRaises(Failure, self.verify)
