"""Канал обращений к ScheduleAgent: маршрут, роль, доставка и сверка."""

from copy import deepcopy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import agent_workflows as flow
import decisions
import local_config
from local_config import Failure, Store


REPO_ID = decisions.REPO_ID
OWNER = 226251363
NOW = int(datetime(2027, 1, 2, 10, 0, tzinfo=timezone.utc).timestamp())
ATT = "a" * 32
GEN = "d" * 32
SNAP = "c" * 64
BASE = "b" * 40


class FakeOC:
    def __init__(self, sessions):
        self.sessions = sessions
        self.messages = {key: [] for key in sessions}
        self.posts = []
        self.fail_post = False
        self.lose_after_post = False

    def __call__(self, method, path, body=None):
        if method == "get":
            return self.get(path)
        if method == "post":
            return self.post(path, body)
        raise Failure("Неизвестный метод OpenCode")

    def get(self, path):
        if path.startswith("/api/session/") and "/message" not in path:
            session = path.split("/")[-1]
            if session not in self.sessions:
                raise Failure("Нет сессии")
            return deepcopy(self.sessions[session])
        if "/message" in path:
            session = path.split("/")[3]
            return deepcopy(self.messages.get(session, []))
        raise Failure("Неизвестный путь OpenCode")

    def post(self, path, body):
        if self.fail_post:
            raise Failure("Нет ответа OpenCode")
        session = path.split("/")[3]
        message = {"id": len(self.posts) + 1, "text": body["text"], "payload": body}
        self.messages.setdefault(session, []).append(message)
        self.posts.append((path, body))
        if self.lose_after_post:
            self.lose_after_post = False
            raise Failure("Ответ после POST потерян")
        return {"id": message["id"]}


class DecisionChannel(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(tmp.name)
        p = patch.object(local_config, "require_checkout")
        p.start()
        self.addCleanup(p.stop)
        self.root = Path.cwd()
        self.replace(decisions, "ROOT", self.root)
        self.replace(decisions, "TREES", self.root / "trees")
        self.target = self.root / "trees" / "ai-7"
        self.target.mkdir(parents=True)
        (self.target / ".git").touch()
        (self.root / ".gitignore").write_text("/.local/\n")
        self.sessions = {
            "ses_sched": dict(id="ses_sched",
                              title="ai-toolchain · ScheduleAgent · основная очередь",
                              location=dict(directory=str(self.root)), time={}),
            "ses_maint": dict(id="ses_maint",
                              title="ai-toolchain · ScheduleAgent · обслуживание",
                              location=dict(directory=str(self.root)), time={}),
            "ses_plan": dict(id="ses_plan", title="ai-toolchain · PlanAgent",
                             location=dict(directory=str(self.root)), time={}),
            "ses_release": dict(id="ses_release", title="ai-toolchain · ReleaseAgent",
                                location=dict(directory=str(self.root)), time={}),
            "ses_spec": dict(id="ses_spec", title="ai-toolchain · SpecAgent",
                             location=dict(directory=str(self.root)), time={}),
            "ses_dev": dict(id="ses_dev", title=f"DevAgent · #7 {ATT}",
                            location=dict(directory=str(self.target)), time={}),
            "ses_review": dict(id="ses_review", title="ReviewAgent",
                               location=dict(directory=str(self.target)), time={}),
        }
        self.oc = FakeOC(self.sessions)
        workspace = {
            "root": str(self.root), "repo_id": REPO_ID, "enabled": True,
            "Scheduler": "ses_sched", "MaintenanceScheduler": "ses_maint",
            "PlanAgent": "ses_plan", "ReleaseAgent": "ses_release", "SpecAgent": "ses_spec",
        }
        self.write("workspace", workspace)
        self.attempt = dict(status="pending", repo_id=REPO_ID, issue=7, issue_id=77,
                            attempt=ATT, snapshot=SNAP, base_sha=BASE)
        self.write("github-dispatch", self.attempt)
        self.ops = dict(self.attempt, goal="e" * 64, generation=GEN, intent=None, done=[])
        self.write("github-operations", self.ops, where=self.target)

    def replace(self, module, name, value):
        p = patch.object(module, name, value)
        self.addCleanup(p.stop)
        return p.start()

    def write(self, service, state, where=None):
        previous = os.getcwd()
        if where is not None:
            os.chdir(where)
        try:
            store = Store(service)
            with store.locked() as lock:
                _, old = store.snapshot()
                with store.stage(state, old, lock) as staged:
                    staged.install()
        finally:
            os.chdir(previous)

    def read(self, service, where=None):
        previous = os.getcwd()
        if where is not None:
            os.chdir(where)
        try:
            return Store(service).snapshot()[0]
        finally:
            os.chdir(previous)

    def identity(self, **changes):
        value = {"route": "primary", "role": "develop", "session": "ses_dev",
                 "issue": 7, "attempt": ATT, "generation": GEN, "step": "assign"}
        value.update(changes)
        return value

    def context(self, **changes):
        return decisions.trusted_context(self.identity(**changes), oc=self.oc,
                                         root=self.root, now=NOW)

    def request_data(self, **changes):
        value = dict(self.identity(), conditions=self.context()["conditions"],
                     question="Как безопасно продолжить?",
                     facts=["Проверка записи не подтверждена", "Дерево задачи чистое"],
                     write_boundary="Только чтение и сверка, без повтора записи",
                     deadline=NOW + 3600,
                     recommendation="Дождаться подтверждения и сверить журнал")
        value.update(changes)
        return value

    def make_request(self, **changes):
        data = self.request_data(**changes)
        return decisions.request(data, oc=self.oc, root=self.root, now=NOW), data

    def decide(self, request_id, decision, *, session="ses_sched", route="primary", now=NOW + 2):
        return decisions.decide({"request": request_id, "route": route, "session": session,
                                 "decision": decision},
                                oc=self.oc, root=self.root, now=now)

    def wait_decision(self, until=None):
        return {"kind": "reversible", "rationale": "Обратимое ожидание безопасно",
                "executor": "develop",
                "action": {"type": "wait", "until": NOW + 120 if until is None else until},
                "next_check": "После назначенного срока сверить журнал",
                "success": "Шаг подтверждён без повторной записи"}

    def test_request_routing_role_binding_delivery_and_report(self):
        first, data = self.make_request()
        request_id = first["request"]
        self.assertEqual(first["state"], "awaiting-decision")
        self.assertEqual(self.oc.posts[0][0], "/api/session/ses_sched/prompt")
        self.assertIn(decisions._request_marker(request_id), self.oc.posts[0][1]["text"])
        # Неизменное обращение дедуплицируется: второй доставки нет.
        repeated = decisions.request(data, oc=self.oc, root=self.root, now=NOW + 1)
        self.assertEqual(repeated["request"], request_id)
        self.assertEqual(len(self.oc.posts), 1)
        self.assertEqual(len(decisions.pending({"route": "primary", "session": "ses_sched"},
                                               oc=self.oc, root=self.root, now=NOW + 1)), 1)
        waiting = decisions.report(root=self.root, now=NOW + 1)
        self.assertEqual(waiting["pending"][0]["state"], "awaiting-decision")
        self.assertEqual(waiting["pending"][0]["reason"], "request-sent")
        self.assertIn("Дождаться решения", waiting["pending"][0]["continuation"])
        shown = decisions.show({"request": request_id, "route": "primary",
                                "session": "ses_sched"}, oc=self.oc, root=self.root)
        self.assertEqual(shown["question"], data["question"])
        # Решение доставляет ответ только в исходную проверенную сессию роли.
        decided = self.decide(request_id, self.wait_decision())
        self.assertEqual(decided["state"], "decided")
        self.assertEqual(self.oc.posts[1][0], "/api/session/ses_dev/prompt")
        self.assertIn(decisions._decision_marker(
            request_id, {"kind": "reversible", "rationale": "Обратимое ожидание безопасно",
                         "executor": "develop", "action": {"type": "wait", "until": NOW + 120},
                         "next_check": "После назначенного срока сверить журнал",
                         "success": "Шаг подтверждён без повторной записи",
                         "owner_question": None}), self.oc.posts[1][1]["text"])
        # Повтор решения и перезапуск не создают вторую доставку.
        self.decide(request_id, self.wait_decision(), now=NOW + 3)
        self.assertEqual(len(self.oc.posts), 2)
        answer = decisions.answer({"request": request_id, "session": "ses_dev"},
                                  oc=self.oc, root=self.root, now=NOW + 4)
        self.assertEqual(answer["kind"], "reversible")
        self.assertEqual(answer["action"], {"type": "wait", "until": NOW + 120})
        before = decisions.report(root=self.root, now=NOW + 4)
        self.assertEqual(before["pending"][0]["state"], "decided")
        self.assertEqual(before["pending"][0]["role"], "develop")
        self.assertEqual(before["pending"][0]["route"], "primary")
        self.assertEqual(before["pending"][0]["continuation"],
                         "После назначенного срока сверить журнал")
        saved = decisions.result({"request": request_id, "session": "ses_dev",
                                  "outcome": "Шаг подтверждён по журналу"},
                                 oc=self.oc, root=self.root, now=NOW + 5)
        self.assertEqual(saved["body"], "Шаг подтверждён по журналу")
        same = decisions.result({"request": request_id, "session": "ses_dev",
                                 "outcome": "Шаг подтверждён по журналу"},
                                oc=self.oc, root=self.root, now=NOW + 6)
        self.assertEqual(same, saved)
        with self.assertRaises(Failure):
            decisions.result({"request": request_id, "session": "ses_dev",
                              "outcome": "Другой результат"},
                             oc=self.oc, root=self.root, now=NOW + 7)
        report = decisions.report(root=self.root, now=NOW + 8)
        public = json.dumps(report, ensure_ascii=False)
        self.assertEqual((report["requests"], report["decisions"]), (1, 1))
        for secret in ("Как безопасно продолжить", "Проверка записи", "Обратимое ожидание",
                       "Шаг подтверждён по журналу", "ghp_", "BEGIN PRIVATE KEY"):
            self.assertNotIn(secret, public)

    def test_wrong_route_role_substitution_and_self_admission(self):
        # Неверный маршрут выдачи.
        with self.assertRaisesRegex(Failure, "маршрут"):
            self.context(route="maintenance", session="ses_maint")
        # Роль без выдачи не может выбрать обслуживание в обход манифеста.
        with self.assertRaisesRegex(Failure, "Маршрут"):
            self.context(route="maintenance", role="plan-agent", session="ses_plan",
                         issue=7, attempt=None, generation=None,
                         engagement="f" * 32, step="blocked")
        # Подмена сессии и роли.
        with self.assertRaises(Failure):
            self.context(role="plan-agent", session="ses_dev", issue=7, attempt=None,
                         generation=None, engagement="f" * 32, step="blocked")
        with self.assertRaisesRegex(Failure, "Сессия роли"):
            self.context(session="ses_review")
        with self.assertRaisesRegex(Failure, "Сессия роли"):
            self.context(role="code-review", session="ses_dev")
        with self.assertRaisesRegex(Failure, "Роль"):
            self.context(role="scheduler")
        with self.assertRaises(Failure):
            self.context(role="develop", session="ses_sched")
        # Самодопуск и смена границ в решении отклоняются.
        first, _ = self.make_request()
        request_id = first["request"]
        with self.assertRaises(Failure):
            self.decide(request_id, dict(self.wait_decision(), approve=True))
        with self.assertRaises(Failure):
            self.decide(request_id, dict(self.wait_decision(),
                                         action={"type": "retry", "scope": "assign"}))
        with self.assertRaises(Failure):
            self.decide(request_id, dict(self.wait_decision(),
                                         action={"type": "write", "scope": "push"}))
        with self.assertRaises(Failure):
            self.decide(request_id, dict(self.wait_decision(),
                                         action={"type": "wait", "until": NOW + 30,
                                                 "labels": ["agent:ready"]}))
        with self.assertRaises(Failure):
            self.decide(request_id, self.wait_decision(), session="ses_dev")
        bad_escalation = {"kind": "escalate", "rationale": "Нужно решение владельца",
                          "executor": "develop", "next_check": "После ответа",
                          "success": "Решение принято",
                          "owner_question": {
                              "reason": "owner-decision",
                              "options": [{"label": "A", "effect": "Первое"},
                                          {"label": "B", "effect": "Второе"}],
                              "recommendation": "A", "continuation": "После ответа"}}
        with self.assertRaisesRegex(Failure, "владельцу"):
            self.decide(request_id, bad_escalation)
        with self.assertRaisesRegex(Failure, "Проверьте поля"):
            self.make_request(approve=True)

    def _set_operation(self, **fields):
        state = self.read("github-operations", where=self.target)
        state.update(fields)
        self.write("github-operations", state, where=self.target)
        return state

    def test_changed_conditions_and_stale_answer(self):
        first, data = self.make_request()
        request_id = first["request"]
        self._set_operation(intent={"key": "k" * 64,
                                    "expected": {"command": "assign", "parent": BASE}})
        # Изменённые условия отклоняют прежнее обращение и устаревшее решение.
        with self.assertRaisesRegex(Failure, "Условия"):
            self.decide(request_id, self.wait_decision())
        with self.assertRaisesRegex(Failure, "Версия условий"):
            decisions.request(data, oc=self.oc, root=self.root, now=NOW + 2)
        changed = self.request_data(conditions=self.context()["conditions"])
        with self.assertRaisesRegex(Failure, "Условия"):
            decisions.request(changed, oc=self.oc, root=self.root, now=NOW + 2)
        # Новое обращение с явным новым идентификатором принимается.
        fresh_data = dict(changed, id="1" * 32)
        fresh = decisions.request(fresh_data, oc=self.oc, root=self.root, now=NOW + 2)
        self.assertNotEqual(fresh["request"], request_id)
        # Ответ, доставленный до смены условий, становится устаревшим.
        self._set_operation(intent=None)
        second, _ = self.make_request(id="2" * 32)
        self.decide(second["request"], self.wait_decision(), now=NOW + 3)
        self._set_operation(intent={"key": "k" * 64,
                                    "expected": {"command": "assign", "parent": BASE}})
        with self.assertRaisesRegex(Failure, "устарел"):
            decisions.answer({"request": second["request"], "session": "ses_dev"},
                             oc=self.oc, root=self.root, now=NOW + 4)
        # Результат исполнения фиксируется после изменения условий без нового решения.
        recorded = decisions.result({"request": second["request"], "session": "ses_dev",
                                     "outcome": "Условия сверены после остановки"},
                                    oc=self.oc, root=self.root, now=NOW + 5)
        self.assertEqual(recorded["body"], "Условия сверены после остановки")

    def test_unknown_write_and_lost_delivery_only_reconcile(self):
        self._set_operation(intent={"key": "k" * 64,
                                    "expected": {"command": "assign", "parent": BASE}})
        context = self.context()
        self.assertIn("write-unknown", context["unknown"])
        first = decisions.request(self.request_data(id="3" * 32,
                                                     conditions=context["conditions"]),
                                  oc=self.oc, root=self.root, now=NOW)
        request_id = first["request"]
        with self.assertRaisesRegex(Failure, "только сверка"):
            self.decide(request_id, self.wait_decision())
        escalation = {"kind": "escalate", "rationale": "Нужно решение владельца",
                      "executor": "owner", "next_check": "После ответа владельца",
                      "success": "Границы сохранены",
                      "owner_question": {
                          "reason": "owner-decision",
                          "options": [{"label": "Ждать", "effect": "Сохраняет блокировку"},
                                      {"label": "Сверить", "effect": "Только чтение"}],
                          "recommendation": "Ждать", "continuation": "После сверки"}}
        with self.assertRaisesRegex(Failure, "только сверка"):
            self.decide(request_id, escalation)
        reconcile = {"kind": "reconcile", "rationale": "Сверка без новых записей",
                     "executor": "develop",
                     "action": {"type": "verify", "scope": "Проверить журнал операций"},
                     "next_check": "После сверки журнала", "success": "Эффект подтверждён"}
        result = self.decide(request_id, reconcile)
        self.assertEqual(result["state"], "decided")
        answer = decisions.answer({"request": request_id, "session": "ses_dev"},
                                  oc=self.oc, root=self.root, now=NOW + 4)
        self.assertEqual(answer["kind"], "reconcile")
        self.assertEqual(answer["action"]["type"], "verify")
        # Потеря ответа на обращение: повтор только сверяет существующую сессию.
        self.oc.lose_after_post = True
        lost_data = self.request_data(id="4" * 32,
                                      conditions=context["conditions"])
        with self.assertRaisesRegex(Failure, "неизвестен"):
            decisions.request(lost_data, oc=self.oc, root=self.root, now=NOW + 5)
        before_posts = len(self.oc.posts)
        self.assertEqual(self.read("github-decisions")["requests"]["4" * 32]
                         ["request_delivery"]["status"], "uncertain")
        decisions.request(lost_data, oc=self.oc, root=self.root, now=NOW + 6)
        self.assertEqual(len(self.oc.posts), before_posts)
        self.assertEqual(self.read("github-decisions")["requests"]["4" * 32]
                         ["request_delivery"]["status"], "sent")
        # Если сообщения нет, повторной записи нет: только ошибка сверки.
        self.oc.fail_post = True
        missing = self.request_data(id="5" * 32,
                                    conditions=context["conditions"])
        with self.assertRaisesRegex(Failure, "неизвестен"):
            decisions.request(missing, oc=self.oc, root=self.root, now=NOW + 7)
        self.oc.fail_post = False
        count = len(self.oc.posts)
        with self.assertRaisesRegex(Failure, "неизвестен"):
            decisions.request(missing, oc=self.oc, root=self.root, now=NOW + 8)
        with self.assertRaisesRegex(Failure, "неизвестен"):
            decisions.reconcile({"request": "5" * 32, "route": "primary",
                                 "session": "ses_sched"},
                                oc=self.oc, root=self.root, now=NOW + 8)
        self.assertEqual(len(self.oc.posts), count)
        # Потеря ответа на решение: только сверка сообщения в сессии роли.
        self.oc.lose_after_post = True
        with self.assertRaisesRegex(Failure, "неизвестен"):
            self.decide("4" * 32, reconcile, now=NOW + 9)
        count = len(self.oc.posts)
        status = decisions.reconcile({"request": "4" * 32, "route": "primary",
                                      "session": "ses_sched"},
                                     oc=self.oc, root=self.root, now=NOW + 10)
        self.assertEqual(status["state"], "decided")
        self.assertEqual(len(self.oc.posts), count)
        self.decide("4" * 32, reconcile, now=NOW + 11)
        self.assertEqual(len(self.oc.posts), count)
        latest = self.read("github-decisions")["requests"]["4" * 32]
        self.assertEqual(latest["decision"]["delivery"]["status"], "sent")

    def test_escalation_and_no_retry_or_suspension_changes(self):
        first, _ = self.make_request()
        request_id = first["request"]
        dispatch_before = self.read("github-dispatch")
        ops_before = self.read("github-operations", where=self.target)
        escalation = {"kind": "escalate", "rationale": "Нужно решение владельца",
                      "executor": "owner", "next_check": "После ответа владельца",
                      "success": "Владелец выбрал вариант",
                      "owner_question": {
                          "reason": "scope",
                          "options": [{"label": "Продолжить", "effect": "Расширяет объём"},
                                      {"label": "Остановиться", "effect": "Сохраняет границы"}],
                          "recommendation": "Остановиться",
                          "continuation": "Владелец подтверждает границы"}}
        out = self.decide(request_id, escalation)
        self.assertEqual(out["state"], "escalated")
        answer = decisions.answer({"request": request_id, "session": "ses_dev"},
                                  oc=self.oc, root=self.root, now=NOW + 4)
        self.assertEqual(answer["kind"], "escalate")
        self.assertEqual(answer["executor"], "owner")
        self.assertEqual(len(answer["owner_question"]["options"]), 2)
        report = decisions.report(root=self.root, now=NOW + 5)
        self.assertEqual(report["escalations"], 1)
        self.assertEqual(report["pending"][0]["state"], "escalated")
        self.assertEqual(report["pending"][0]["reason"], "owner-escalation")
        self.assertEqual(json.dumps(report, ensure_ascii=False).count("Продолжить"), 0)
        # #71: обращение, ожидание и сверка не меняют выдачу и операции.
        self.assertEqual(self.read("github-dispatch"), dispatch_before)
        self.assertEqual(self.read("github-operations", where=self.target), ops_before)
        # #60: автоматический повтор записи не входит в допустимые действия.
        second, _ = self.make_request(id="7" * 32)
        with self.assertRaisesRegex(Failure, "повтор"):
            self.decide(second["request"], dict(
                self.wait_decision(),
                action={"type": "request-recovery", "resource": "retry"}), now=NOW + 3)
        self.assertEqual(self.read("github-dispatch"), dispatch_before)
        self.assertEqual(self.read("github-operations", where=self.target), ops_before)

    def test_deadline_and_manifest_role_engagement(self):
        with self.assertRaisesRegex(Failure, "Срок"):
            self.make_request(deadline=NOW - 1)
        first, _ = self.make_request()
        with self.assertRaisesRegex(Failure, "Срок"):
            self.decide(first["request"], self.wait_decision(), now=NOW + 3601)
        # Роль без выдачи использует идентификатор поручения и манифест workspace.
        data = {"route": "primary", "role": "plan-agent", "session": "ses_plan",
                "issue": 7, "engagement": "f" * 32, "step": "blocked"}
        context = decisions.trusted_context(data, oc=self.oc, root=self.root, now=NOW)
        self.assertEqual(context["scheduler"], "ses_sched")
        request = dict(data, conditions=context["conditions"],
                       question="Переставить независимые шаги?",
                       facts=["План не меняет границы задачи"],
                       write_boundary="Только планирование без публикации",
                       deadline=NOW + 600, recommendation="Переставить шаги")
        out = decisions.request(request, oc=self.oc, root=self.root, now=NOW)
        self.assertEqual(out["state"], "awaiting-decision")
        decision = {"kind": "reversible", "rationale": "Шаги независимы",
                    "executor": "plan-agent",
                    "action": {"type": "reorder", "steps": ["plan", "verify"]},
                    "next_check": "После перестановки", "success": "Порядок сохранён"}
        decided = self.decide(out["request"], decision)
        self.assertEqual(decided["state"], "decided")
        self.assertEqual(self.oc.posts[-1][0], "/api/session/ses_plan/prompt")

    def test_review_role_and_maintenance_route(self):
        review = self.context(role="code-review", session="ses_review", step="review")
        self.assertEqual(review["scheduler"], "ses_sched")
        review_data = dict(self.identity(role="code-review", session="ses_review", step="review"),
                           conditions=review["conditions"],
                           question="Проверить исправление?",
                           facts=["Исправление относится к замечанию"],
                           write_boundary="Только проверка без публикации",
                           deadline=NOW + 600, recommendation="Продолжить проверку")
        request = decisions.request(review_data, oc=self.oc, root=self.root, now=NOW)
        decision = {"kind": "reversible", "rationale": "Исправление можно проверить",
                    "executor": "code-review",
                    "action": {"type": "verify", "scope": "Сверить исправление с замечанием"},
                    "next_check": "После ответа ревьюера", "success": "Замечание проверено"}
        self.assertEqual(self.decide(request["request"], decision)["state"], "decided")
        self.assertEqual(self.oc.posts[-1][0], "/api/session/ses_review/prompt")
        # Отдельный маршрут обслуживания адресует MaintenanceScheduler.
        attempt = "f" * 32
        issue_id = 88
        state = dict(status="pending", repo_id=REPO_ID, issue=8, issue_id=issue_id,
                     attempt=attempt, snapshot=SNAP, base_sha=BASE, lane="maintenance")
        self.write("github-dispatch-maintenance", state)
        target = self.root / "trees" / "ai-8"
        target.mkdir(parents=True)
        (target / ".git").touch()
        self.write("github-operations", dict(state, goal="e" * 64, generation="9" * 32,
                                              intent=None, done=[]), where=target)
        dev2 = dict(id="ses_dev2", title=f"DevAgent · #8 {attempt}",
                    location=dict(directory=str(target)), time={})
        self.oc.sessions["ses_dev2"] = dev2
        self.oc.messages["ses_dev2"] = []
        data = {"route": "maintenance", "role": "develop", "session": "ses_dev2",
                "issue": 8, "attempt": attempt, "generation": "9" * 32, "step": "assign"}
        context = decisions.trusted_context(data, oc=self.oc, root=self.root, now=NOW)
        self.assertEqual(context["scheduler"], "ses_maint")
        request_data = dict(data, conditions=context["conditions"],
                            question="Продолжить обслуживание?",
                            facts=["Выдача относится к обслуживанию"],
                            write_boundary="Только восстановление CLI и тестов",
                            deadline=NOW + 600, recommendation="Продолжить проверку")
        out = decisions.request(request_data, oc=self.oc, root=self.root, now=NOW)
        self.assertEqual(self.oc.posts[-1][0], "/api/session/ses_maint/prompt")
        decision = {"kind": "reversible", "rationale": "Ожидание безопасно",
                    "executor": "develop",
                    "action": {"type": "wait", "until": NOW + 60},
                    "next_check": "После срока", "success": "Состояние сверено"}
        with self.assertRaises(Failure):
            self.decide(out["request"], decision, route="primary", session="ses_sched")
        self.assertEqual(self.decide(out["request"], decision, route="maintenance",
                                     session="ses_maint")["state"], "decided")
        self.assertEqual(self.oc.posts[-1][0], "/api/session/ses_dev2/prompt")

    def test_previous_display_and_dev_titles_remain_bound(self):
        state = self.read("workspace")
        for scheduler_title, maintenance_title in (
                ("ai-toolchain · SchedulerAgent · основная очередь",
                 "ai-toolchain · SchedulerAgent · обслуживание"),
                ("ai-toolchain · Scheduler", "ai-toolchain · MaintenanceScheduler")):
            with self.subTest(scheduler=scheduler_title):
                self.oc.sessions["ses_sched"]["title"] = scheduler_title
                self.oc.sessions["ses_maint"]["title"] = maintenance_title
                self.assertEqual(decisions._scheduler_session(
                    state, "primary", self.root, self.oc), "ses_sched")
                self.assertEqual(decisions._scheduler_session(
                    state, "maintenance", self.root, self.oc), "ses_maint")
                for dev_title in (f"DevAgent · queue #7 {ATT}", f"queue #7 {ATT}"):
                    self.oc.sessions["ses_dev"]["title"] = dev_title
                    context = self.context()
                    self.assertEqual(context["scheduler"], "ses_sched")
                self.oc.sessions["ses_dev"]["title"] = f"DevAgent · #7 {ATT}"
        # Смена заголовка на чужой отклоняется для обоих маршрутов.
        self.oc.sessions["ses_maint"]["title"] = self.oc.sessions["ses_sched"]["title"]
        with self.assertRaises(Failure):
            decisions._scheduler_session(state, "maintenance", self.root, self.oc)

    def test_corrupt_journal_rejected(self):
        self.make_request()
        manifest = self.root / ".local/config/github-decisions/manifest.json"
        state = json.loads(manifest.read_text())
        row = next(iter(state["requests"].values()))
        row["role"] = "intruder"
        manifest.write_text(json.dumps(state))
        manifest.chmod(0o600)
        with self.assertRaises(Failure):
            decisions.report(root=self.root)

    def test_cli_wrapper_uses_decision_module(self):
        scripts = Path(__file__).resolve().parents[1] / "scripts"
        with tempfile.TemporaryDirectory(prefix="decision cli ") as temp:
            root = Path(temp)
            copy = root / "scripts"
            copy.mkdir()
            shutil.copy(scripts / "python-cli.sh", copy)
            shutil.copy(scripts / "decision-cli.sh", copy)
            (copy / "decision-cli.py").write_text(
                "import json, sys\nprint(json.dumps(sys.argv[1:]))\n")
            result = subprocess.run(["sh", str(copy / "decision-cli.sh"), "report"],
                                    cwd=root, env={"PATH": os.environ["PATH"], "HOME": temp},
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout), ["report"])


if __name__ == "__main__":
    unittest.main()
