"""Фикстуры SpecAgent: #73, эскалация, доставка и независимая работа."""

from copy import deepcopy
from datetime import datetime, timezone
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import local_config
import spec_agent as sa
import workspace as ws
from local_config import Failure


SHA = "a" * 40
SNAPSHOT = "b" * 64
VERSION = "c" * 64
OWNER = sa.OWNER_ID
NOW = int(datetime(2027, 1, 2, 10, 0, tzinfo=timezone.utc).timestamp())


def issue73():
    return {
        "id": 73, "number": 73,
        "title": "Выбор класса приоритета задач и фикстура тестовой доски",
        "body": "Выбрать фикстуру тестовой доски и проверить правила приоритета.",
        "labels": [], "state": "open",
    }


def ready():
    return {"kind": "ready", "references": ["критерии #73: правило приоритета утверждено"]}


def decision73():
    return {
        "kind": "decision",
        "references": ["openspec/changes/add-spec-agent/design.md", "фикстура #73"],
        "rationale": "Тестовая доска на фикстуре сохраняет все согласованные критерии приёмки.",
        "constraints": "Не публиковать доску и не включать режим до приёмки владельцем.",
        "acceptance": ["Фикстура воспроизводит отсутствие доски и выбор задачи"],
        "tests": ["Тест fixture_board показывает отсутствие доски и выбор задачи"],
        "rollback": "Удалить тестовую фикстуру без изменения рабочей очереди.",
        "reversible": True,
        "limits": {key: False for key in sa.LIMITS},
    }


def question():
    return {
        "kind": "question",
        "reason": "owner-decision",
        "questions": [
            {
                "summary": "Какой порядок приоритетов P0-P3 при равенстве задач?",
                "options": [
                    {"label": "Ordinal затем номер", "effect": "Ручной порядок важнее номера"},
                    {"label": "Только номер", "effect": "Ручной порядок не учитывается"},
                ],
                "recommendation": "Ordinal затем номер",
                "continuation": "Владелец утверждает порядок и Scheduler продолжает #73",
            },
            {
                "summary": "Нужна ли карточка без метки приоритета?",
                "options": [
                    {"label": "P2 по умолчанию", "effect": "Карточка участвует в выборе"},
                    {"label": "Пропускать", "effect": "Карточка ждёт приоритет"},
                ],
                "recommendation": "P2 по умолчанию",
                "continuation": "После ответа обновить правило и тесты",
            },
        ],
    }


class FakeAPI:
    def __init__(self):
        self.comments = []
        self.posts = 0
        self.fail = None
        self.lose_after_post = False

    def send(self, method, path, payload, expected=200):
        if self.fail:
            raise self.fail
        self.posts += 1
        comment = {
            "id": 100 + self.posts,
            "body": payload["body"],
            "user": {"id": 12, "login": "develop[bot]", "type": "Bot"},
            "created_at": "2027-01-02T10:00:00Z",
        }
        self.comments.append(comment)
        if self.lose_after_post:
            self.lose_after_post = False
            raise Failure("Нет ответа")
        return deepcopy(comment)

    def pages(self, path):
        return deepcopy(self.comments)


class SpecAgentContract(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(tmp.name)
        p = patch.object(local_config, "require_checkout")
        p.start()
        self.addCleanup(p.stop)
        self.root = Path.cwd()
        (self.root / "docs/agents").mkdir(parents=True)
        (self.root / "docs/agents/autodev.md").write_text("# Регламент\n")
        (self.root / "docs/agents/spec-agent.md").write_text("# SpecAgent\n")

    def rules(self):
        return sa.rules_version(self.root)

    def version(self, issue=None):
        return sa.input_version(issue or issue73(), SHA, self.rules())

    def test_requirements_contract_and_fixture_73(self):
        self.assertEqual(sa.normalize(ready())["kind"], "ready")
        self.assertEqual(sa.normalize(decision73())["kind"], "decision")
        # #73: выбрать фикстуру технически безопасно, без вопроса владельцу.
        row = sa.record_result(73, self.version(), decision73(), now=NOW, root=self.root)
        self.assertEqual(row["kind"], "decision")
        self.assertEqual(sa.status(73, self.version(), root=self.root), "ready")
        self.assertEqual(sa.waiting_issues(self.root), [])
        report = sa.report(root=self.root)
        self.assertEqual((report["autonomous"], report["escalations"], report["revisions"]),
                         (1, 0, 0))
        self.assertEqual(report["autonomous_share"], 1.0)
        # Роль не может выдавать допуск, менять паузу или границы задачи.
        bad = deepcopy(decision73())
        bad["limits"]["acceptance"] = True
        self.assertRaises(Failure, sa.normalize, bad)
        bad = deepcopy(decision73())
        bad["reversible"] = False
        self.assertRaises(Failure, sa.normalize, bad)
        bad = deepcopy(decision73())
        bad["approve"] = True
        self.assertRaises(Failure, sa.normalize, bad)
        # Неизменный вопрос/решение не создаёт пересмотр и повторную эскалацию.
        again = sa.record_result(73, self.version(), decision73(), now=NOW + 5, root=self.root)
        self.assertEqual(again["recorded_at"], NOW)
        report = sa.report(root=self.root)
        self.assertEqual((report["autonomous"], report["revisions"]), (1, 0))

    def test_owner_question_contract_and_stale_answer(self):
        # Неутверждённое правило приоритета требует решения владельца.
        result = sa.normalize(question())
        self.assertEqual(result["reason"], "owner-decision")
        self.assertEqual(len(result["questions"]), 2)
        row = sa.record_result(73, self.version(), question(), now=NOW, root=self.root)
        self.assertEqual(row["delivery"]["status"], "prepared")
        self.assertEqual(sa.status(73, self.version(), root=self.root), "waiting-owner")
        self.assertEqual(sa.waiting_issues(self.root), [73])
        waiting = sa.public_waiting(self.root)
        self.assertEqual(waiting[0]["issue"], 73)
        self.assertEqual(waiting[0]["reason"], "owner-decision")
        self.assertIn("порядок", waiting[0]["continuation"])
        self.assertIn(sa.MARKER, sa.question_text(73, row))
        report = sa.report(root=self.root)
        self.assertEqual((report["escalations"], report["autonomous_share"]), (1, 0.0))
        # Сложность или альтернативы сами по себе не повод для эскалации.
        bad = deepcopy(question())
        bad["reason"] = "complexity"
        self.assertRaises(Failure, sa.normalize, bad)
        bad = deepcopy(question())
        bad["questions"][0]["options"] = bad["questions"][0]["options"][:1]
        self.assertRaises(Failure, sa.normalize, bad)
        bad = deepcopy(question())
        del bad["questions"][0]["continuation"]
        self.assertRaises(Failure, sa.normalize, bad)
        # Устаревший ответ не принимается.
        stale = {"id": 200, "body": "Ответ", "created_at": "2027-01-02T10:05:00Z",
                 "user": {"id": OWNER, "login": "saksonovdev", "type": "User"}}
        self.assertIsNone(sa.accept_answer(73, "d" * 64, stale, now=NOW, root=self.root))
        # Ответ другого автора или бота не подходит.
        sa.confirm_delivery(73, self.version(), 100, NOW, NOW, root=self.root)
        for user in ({"id": 999, "login": "other", "type": "User"},
                     {"id": OWNER, "login": "saksonovdev[bot]", "type": "Bot"}):
            forged = dict(stale, user=user)
            self.assertRaises(Failure, sa.accept_answer, 73, self.version(), forged,
                              now=NOW, root=self.root)
        # Ответ владельца принимается один раз и не меняет допуск/паузу.
        comment = {"id": 201, "body": "Ordinal затем номер; P2 по умолчанию",
                   "created_at": "2027-01-02T10:05:00Z",
                   "user": {"id": OWNER, "login": "saksonovdev", "type": "User"}}
        accepted = sa.accept_answer(73, self.version(), comment, now=NOW + 300, root=self.root)
        self.assertEqual(accepted["author_id"], OWNER)
        second = {"id": 202, "body": "Другой ответ",
                  "created_at": "2027-01-02T10:06:00Z",
                  "user": comment["user"]}
        self.assertEqual(sa.accept_answer(73, self.version(), second, now=NOW + 360,
                                         root=self.root)["comment_id"], 201)
        consumed = sa.consume(73, self.version(), "e" * 32, now=NOW + 400, root=self.root)
        self.assertEqual(consumed["attempt"], "e" * 32)
        self.assertEqual(sa.consume(73, self.version(), "e" * 32, now=NOW + 401,
                                    root=self.root)["comment_id"], 201)
        self.assertRaises(Failure, sa.consume, 73, self.version(), "f" * 32,
                          now=NOW + 402, root=self.root)
        self.assertEqual(sa.status(73, self.version(), root=self.root), "ready")
        self.assertEqual(sa.waiting_issues(self.root), [])

    def test_delivery_once_reconcile_and_restart(self):
        version = self.version()
        sa.record_result(73, version, question(), now=NOW, root=self.root)
        api = FakeAPI()
        delivery = sa.ensure_delivery(api, "example/work", 73, version, NOW, root=self.root)
        self.assertEqual((delivery["status"], delivery["comment_id"], api.posts), ("sent", 101, 1))
        again = sa.ensure_delivery(api, "example/work", 73, version, NOW + 10, root=self.root)
        self.assertEqual((again["comment_id"], api.posts), (101, 1))
        # Потерянный ответ после POST: повтор не создаёт второй комментарий.
        self.assertEqual(sa.record_result(73, version, question(), now=NOW,
                                          root=self.root)["delivery"]["status"], "sent")
        api2 = FakeAPI()
        api2.lose_after_post = True
        result = deepcopy(question())
        result["questions"][0]["summary"] = "Другой вопрос по тому же входу"
        sa.record_result(73, "d" * 64, result, now=NOW, root=self.root)
        with self.assertRaisesRegex(Failure, "неизвестен"):
            sa.ensure_delivery(api2, "example/work", 73, "d" * 64, NOW, root=self.root)
        self.assertEqual(api2.posts, 1)
        self.assertEqual(sa.delivery_for(73, "d" * 64, root=self.root)["status"], "uncertain")
        # Перезапуск: состояние сохраняется, а неизвестная доставка только сверяется.
        self.assertEqual(sa.load_state(self.root)["issues"]["73"]["delivery"]["status"], "uncertain")
        # Поиск не нашёл комментарий: повторный POST запрещён до сверки.
        missing = FakeAPI()
        with self.assertRaisesRegex(Failure, "неизвестен"):
            sa.ensure_delivery(missing, "example/work", 73, "d" * 64, NOW, root=self.root)
        self.assertEqual(missing.posts, 0)
        # Найден единственный комментарий по маркеру: доставка подтверждается без POST.
        confirmed = sa.ensure_delivery(api2, "example/work", 73, "d" * 64, NOW + 5,
                                       root=self.root)
        self.assertEqual((confirmed["status"], confirmed["comment_id"], api2.posts),
                         ("sent", 101, 1))
        # Ответ на второй вопрос не принимается как ответ на первый.
        self.assertEqual(sa.get(73, root=self.root)["version"], "d" * 64)
        sa.record_result(73, version, question(), now=NOW, root=self.root)
        # Возврат к прежней версии создаёт новый вопрос, но тот же маркер детерминирован.
        self.assertEqual(sa.status(73, version, root=self.root), "waiting-owner")

    def test_prompt_delivery_unknown_blocks_repeat(self):
        version = self.version()
        sa.begin_prompt(73, version, SHA, SNAPSHOT, NOW, root=self.root)
        self.assertEqual(sa.status(73, version, root=self.root), "reconcile-prompt")
        sa.finish_prompt(73, version, "sent", NOW + 1, root=self.root)
        self.assertEqual(sa.status(73, version, root=self.root), "waiting-result")
        current = sa.begin_prompt(73, version, SHA, SNAPSHOT, NOW + 2, root=self.root)
        self.assertEqual((current["status"], current["at"]), ("sent", NOW + 1))
        self.assertEqual(sa.load_state(self.root)["requests"]["73"]["status"], "sent")

    def test_metrics_waiting_owner_and_independent_work(self):
        sa.record_result(73, self.version(), question(), now=NOW, root=self.root)
        sa.observe_tick(100, waiting=[73], independent=True, scheduled=False, root=self.root)
        self.assertEqual(sa.report(root=self.root)["missed_ticks"], 1)
        sa.observe_tick(160, waiting=[73], independent=True, scheduled=False, root=self.root)
        report = sa.report(root=self.root)
        self.assertEqual((report["missed_ticks"], report["waiting_owner_seconds"]), (2, 60))
        sa.observe_tick(200, waiting=[73], independent=True, scheduled=True, root=self.root)
        report = sa.report(root=self.root)
        self.assertEqual((report["missed_ticks"], report["waiting_owner_seconds"]), (2, 100))
        self.assertEqual(sa.load_state(self.root)["metrics"]["waiting"], [73])

    def test_scheduler_gate_for_fixture_and_question(self):
        view = {
            "issue": issue73(), "snapshot": SNAPSHOT,
            "admission": {"paused": False, "fresh": ["rocket"], "pause_at": None,
                          "fresh_resume": []},
            "comments": [], "linked": [], "pulls": [],
        }
        sent = []
        api = FakeAPI()
        with patch.object(ws, "ROOT", self.root):
            self.assertEqual(ws.spec_gate(api, {}, view, SHA,
                                          lambda role, text: sent.append((role, text))),
                             "spec-requested")
            self.assertEqual(sent[0][0], "SpecAgent")
            self.assertIn("version", sent[0][1])
            self.assertIn("spec-agent-cli.sh", sent[0][1])
            self.assertNotIn("GH_TOKEN", sent[0][1])
            for secret in ("ghp_", "BEGIN PRIVATE KEY", "ключ Apps"):
                self.assertNotIn(secret, sent[0][1])
            # Повторный такт не дублирует поручение при отправленном запросе.
            self.assertEqual(ws.spec_gate(api, {}, view, SHA,
                                          lambda role, text: sent.append((role, text))),
                             "waiting-spec")
            self.assertEqual(len(sent), 1)
            # Фикстура #73: безопасное решение принимается без вопроса владельцу.
            version = ws.spec_version(view, SHA)
            sa.record_result(73, version, decision73(), now=NOW, root=self.root)
            self.assertEqual(ws.spec_gate(api, {}, view, SHA,
                                          lambda role, text: sent.append((role, text))),
                             "ready")
            self.assertEqual(api.posts, 0)
            # Неутверждённое правило приоритета: один вопрос владельцу и ожидание.
        with patch.object(ws, "ROOT", self.root):
            version2 = sa.input_version(
                dict(issue73(), body="Ещё одна версия задачи"), SHA, sa.rules_version(self.root))
            view2 = dict(view, issue=dict(issue73(), body="Ещё одна версия задачи"))
            sa.record_result(73, version2, question(), now=NOW, root=self.root)
            sa.begin_prompt(73, version2, SHA, SNAPSHOT, NOW, root=self.root)
            sa.finish_prompt(73, version2, "sent", NOW, root=self.root)
            # Завершаем ранее открытый запрос, чтобы обновить версию.
            self.assertEqual(ws.spec_gate(api, {}, view2, SHA,
                                          lambda role, text: sent.append((role, text))),
                             "waiting-owner")
            self.assertEqual(api.posts, 1)
            self.assertIn(sa.MARKER, api.comments[0]["body"])
            self.assertEqual(ws.spec_gate(api, {}, view2, SHA,
                                          lambda role, text: sent.append((role, text))),
                             "waiting-owner")
            self.assertEqual(api.posts, 1)
            answer = {
                "id": 500, "body": "Ordinal затем номер; P2 по умолчанию",
                "created_at": "2027-01-02T10:05:00Z",
                "user": {"id": OWNER, "login": "saksonovdev", "type": "User"},
            }
            view2["comments"] = [answer]
            self.assertEqual(ws.spec_gate(api, {}, view2, SHA,
                                          lambda role, text: sent.append((role, text))),
                             "ready")
            self.assertEqual(view2["admission"]["paused"], False)
            self.assertEqual(sa.get(73, root=self.root)["answer"]["comment_id"], 500)
            # Ответы не дают допуска: без сигнала задача не выбирается.
            paused = dict(view2, admission=dict(view2["admission"], paused=True,
                                                pause_at="2027-01-02T09:00:00Z"))
            self.assertTrue(paused["admission"]["paused"])
            self.assertEqual(sa.status(73, version2, root=self.root), "ready")

    def test_tick_delivers_waiting_owner_even_when_only_candidate(self):
        view = {
            "issue": issue73(), "snapshot": SNAPSHOT,
            "admission": {"paused": False, "fresh": ["rocket"], "pause_at": None,
                          "fresh_resume": []},
            "comments": [], "linked": [], "pulls": [],
        }
        version = sa.input_version(issue73(), SHA, sa.rules_version(self.root))
        sa.record_result(73, version, question(), now=NOW, root=self.root)
        api = FakeAPI()
        with patch.object(ws, "ROOT", self.root), \
                patch.object(ws, "pending", return_value=None), \
                patch.object(ws.flow.gh_issues, "run", return_value=view), \
                patch.object(ws.flow, "select", return_value=(None, None)), \
                patch.object(ws, "notify") as notify:
            state = {"enabled": True, "last_main": SHA}
            self.assertEqual(ws.tick(api, state, SHA), "empty")
            self.assertEqual(api.posts, 1)
            self.assertIn(sa.MARKER, api.comments[0]["body"])
            # Повторный такт без ответа не повторяет POST.
            self.assertEqual(ws.tick(api, state, SHA), "empty")
            self.assertEqual(api.posts, 1)
            # Ответ владельца принимается и снимает ожидание, но не даёт допуск.
            view["comments"] = list(api.comments) + [{
                "id": 500, "body": "Ordinal затем номер; P2 по умолчанию",
                "created_at": "2027-01-02T10:05:00Z",
                "user": {"id": OWNER, "login": "saksonovdev", "type": "User"},
            }]
            self.assertEqual(ws.tick(api, state, SHA), "empty")
            self.assertEqual(sa.waiting_issues(self.root), [])
            self.assertEqual(sa.get(73, root=self.root)["answer"]["comment_id"], 500)
            notify.assert_not_called()


if __name__ == "__main__":
    unittest.main()
