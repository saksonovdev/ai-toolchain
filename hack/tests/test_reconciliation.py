"""Прерывания в одной рабочей копии. Сеть и рабочие журналы не используются."""

from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import local_config
import reconciliation as rc
import review_recovery
import release
import workspace
from test_gh_review import BASE, DATA, HEAD, Fixture


TIP = "c" * 40
TREE = "d" * 40
ISSUE = dict(number=7, id=77, title="Проверка", body="Цель", state="open", assignees=[], labels=[])
ATTEMPT = dict(status="pending", repo_id=11, issue=7, issue_id=77, attempt="a" * 32,
               snapshot="b" * 64, base_sha=BASE)


class Reconciliation(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(tmp.name)
        self.root = Path.cwd()
        self.replace(local_config, "require_checkout")
        self.replace(rc, "ROOT", self.root)
        self.replace(rc, "TREES", self.root / "trees")
        self.target = rc.TREES / "ai-7"
        self.target.mkdir(parents=True)
        (self.target / ".git").touch()
        self.replace(rc.gh_runtime, "current", Mock(return_value={}))
        self.git = self.replace(rc, "_git")
        self.git.side_effect = self.local
        self.api = Fixture()
        self.api.bots = dict(self.api.bots, develop=dict(id=12, login="dev[bot]"))
        self.api.pr.update(id=30, node_id="PR", user=self.api.bots["develop"],
                           title="Тема", body="Closes #7")
        self.api.pr["head"]["ref"] = "ai/7"
        self.view = dict(issue=dict(ISSUE), snapshot=ATTEMPT["snapshot"], linked=[], pulls=[], workspace_base=BASE,
                         history=[], actors={}, repo_id=11, admission=dict(fresh=["rocket"],
                         paused=False, pause_at=None, fresh_resume=[]))
        self.store = rc.Store("github-dispatch")
        with self.store.locked() as lock:
            rc.flow.save(self.store, lock, None, ATTEMPT)
        with rc.directory(self.target):
            rc.initialize(ATTEMPT, ISSUE, False)

    def replace(self, module, name, *args):
        p = patch.object(module, name, *args)
        self.addCleanup(p.stop)
        return p.start()

    def local(self, *args):
        return {"--show-toplevel": str(self.target), "--git-common-dir": str(self.root / ".git"),
                "HEAD": "refs/heads/ai/7" if args[0] == "symbolic-ref" else HEAD,
                "--ignore-submodules=none": "", HEAD + "^{tree}": TREE, TIP + "^{tree}": TREE}[args[-1]]

    @contextmanager
    def operations(self):
        with rc.locked(ATTEMPT, {}) as journal:
            yield journal

    def test_interruption_before_effect_unknown_and_after_confirmation(self):
        for command in ("assign", "commit", "push", "pr", "request-review", "review",
                        "issue-resolve-thread", "merge"):
            effect = dict(command=command, parent=HEAD)
            with self.subTest(command=command), self.operations() as ops:
                self.assertIsNone(ops.state["intent"])
                ops.begin(effect)
                with self.assertRaises(rc.Failure), self.operations():
                    pass
            with self.operations() as reopened:
                self.assertEqual(reopened.state["intent"]["expected"], effect)
                self.assertRaises(rc.Failure, reopened.begin, effect)
                reopened.confirm()
            with self.operations() as reopened:
                self.assertEqual(reopened.last(command), effect)
                self.assertRaises(rc.Failure, reopened.begin, effect)

    def test_lost_assignment_and_stale_generation(self):
        view = self.replace(rc, "read_view")
        view.return_value = self.view
        data = dict(issue=7, source="queue", cleared=True, generation=ATTEMPT["attempt"],
                    snapshot=ATTEMPT["snapshot"])
        writes = []

        def lost(api, command, payload):
            api.before_write()
            writes.append(command)
            self.view["issue"]["assignees"] = [api.bots["develop"]]
            raise rc.Failure("Нет ответа")

        with rc.directory(self.target):
            self.assertRaises(rc.Failure, rc.guarded_write, self.api, "assign", data, lost)
            self.assertRaises(rc.Failure, rc.guarded_write, self.api, "assign", data, lost)
        with self.operations() as ops:
            self.assertEqual(rc.recover_effect(self.api, ops, self.view, BASE, None, None, None), "confirmed")
            ops.save(generation="d" * 32)
        with rc.directory(self.target):
            self.assertRaises(rc.Failure, rc.guarded_write, self.api, "assign", data, lost)
        self.assertEqual(writes, ["assign"])

    def test_pause_revocation_and_changed_goal(self):
        with self.operations() as ops:
            for change in (dict(paused=True), dict(fresh=[]), dict(pause_at="now")):
                view = dict(self.view, admission=dict(self.view["admission"], **change))
                self.assertRaises(rc.Failure, rc.admitted, view, ops.state)
            self.assertRaises(rc.Failure, rc.admitted, dict(self.view, issue=dict(ISSUE, body="Другое")), ops.state)

    def test_worker_session_accepts_new_and_previous_titles(self):
        from urllib.parse import unquote
        suffix = "#7 " + ATTEMPT["attempt"]
        for title in (f"DevAgent · {suffix}", f"DevAgent · queue {suffix}", f"queue {suffix}"):
            with self.subTest(title=title):
                session = dict(id="ses_test", title=title, time={},
                               location=dict(directory=str(self.target)))
                paths = []

                def oc(method, path, body=None):
                    self.assertEqual(method, "get")
                    paths.append(path)
                    if path.endswith("/active"):
                        return {}
                    self.assertEqual(unquote(path.split("search=", 1)[1]), suffix)
                    return [session]

                self.assertEqual(rc.worker_session(ATTEMPT, oc), ("ses_test", False))
                self.assertTrue(any("search=" in path for path in paths))
        old = dict(id="ses_old", title=f"DevAgent · queue {suffix}", time={},
                   location=dict(directory=str(self.target)))
        new = dict(id="ses_new", title=f"DevAgent · {suffix}", time={},
                   location=dict(directory=str(self.target)))

        def conflict(method, path, body=None):
            return [old, new] if "search=" in path else {}

        with self.assertRaises(rc.Failure):
            rc.worker_session(ATTEMPT, conflict)

    def paused_worker(self):
        self.view["admission"].update(paused=True, fresh=[], pause_at="2026-01-01T10:00:00Z")
        self.view["issue"].update(issue_dependencies_summary={"blocked_by": 0})
        self.views = {7: self.view}
        self.replace(rc.gh_issues, "run").side_effect = lambda api, cmd, data: self.views[data["issue"]]
        self.replace(self.api, "pages").return_value = []
        get = self.api.get
        self.replace(self.api, "get").side_effect = lambda path: ISSUE if path.endswith("/issues/7") else get(path)
        self.git.side_effect = lambda *a: BASE if a == ("rev-parse", "HEAD") else self.local(*a)
        self.session = dict(id="ses_test", title="DevAgent · queue #7 " + ATTEMPT["attempt"], time={},
                            location=dict(directory=str(self.target)))
        self.active, self.prompts = {}, []

        def oc(method, path, body=None):
            if method == "post":
                self.prompts.append(path)
            elif path.endswith("/active"):
                return self.active
            elif path.endswith("/ses_review"):
                return dict(self.session, id="ses_review", title="ReviewAgent")
            else:
                return [self.session]

        self.oc = oc

    def pause_tick(self):
        return rc.reconcile(self.api, ATTEMPT, {}, BASE, self.oc)

    def test_suspend_select_independent_and_restore_same_attempt(self):
        self.paused_worker()
        draft = self.target / "draft"
        draft.write_text("A")
        self.assertEqual(self.pause_tick(), "suspended")
        rows = []
        current, previous = rc.flow.read_state(self.store, 11, suspended=rows)
        self.assertIsNone(current)
        self.assertEqual(rows[0]["attempt"], ATTEMPT)
        self.assertNotEqual(rows[0]["generation"], ATTEMPT["attempt"])
        self.assertRaises(rc.Failure, rc.flow.current_attempt, 11, 7)
        self.assertIsNone(rc.restore(self.api, "primary", {}, BASE, self.oc))
        for n, summary in ((8, {"blocked_by": 1}), (9, {}), (10, {"blocked_by": 0})):
            self.views[n] = dict(self.view, issue=dict(ISSUE, number=n, id=100 + n,
                                 issue_dependencies_summary=summary),
                                 admission=dict(paused=False, fresh=["rocket"]))
        queue = [v["issue"] for v in self.views.values()]
        self.assertEqual(rc.flow.select(self.api, queue=queue)[0]["issue"], 10)
        self.view["issue"]["labels"] = [{"name": "agent:maintenance"}]
        self.assertEqual(rc.flow.select(self.api, "maintenance", queue=queue), (None, None))
        self.view["issue"]["labels"] = []
        self.view["admission"].update(paused=False, fresh=["rocket"])
        self.assertIsNone(rc.restore(self.api, "primary", {}, BASE, self.oc))
        self.view["admission"]["fresh_resume"] = ["rocket"]

        def launch(other):
            self.assertEqual(other["issue"], 10)
            self.assertEqual(rc.flow.current_attempt(11, 10), other)
            self.assertRaises(rc.Failure, rc.restore, self.api, "primary", {}, BASE, self.oc)

        rc.gh_issues.run.side_effect = lambda api, cmd, data: queue if cmd == "queue" else self.views[data["issue"]]
        with patch.object(rc.flow, "clean_main", return_value=BASE):
            result = rc.flow.handle(self.api, "implement-issue", {}, launch=launch, confirm_result=lambda *_: 4)
        self.assertEqual(result["status"], "completed")
        self.view["issue"]["body"] = "Новая цель"
        self.assertRaises(rc.Failure, rc.restore, self.api, "primary", {}, BASE, self.oc)
        self.view["issue"]["body"] = ISSUE["body"]
        self.assertEqual(rc.restore(self.api, "primary", {}, BASE, self.oc), "restored")
        self.assertEqual(rc.flow.current_attempt(11, 7), ATTEMPT)
        self.assertEqual(draft.read_text(), "A")
        self.assertEqual(self.pause_tick(), "assign")
        self.assertEqual(self.pause_tick(), "reconcile:assign")
        self.assertEqual(self.prompts, ["/api/session/ses_test/prompt"])

    def test_waiting_owner_suspend_independent_and_single_return(self):
        self.paused_worker()
        self.view["admission"].update(paused=False, fresh=["rocket"],
                                      pause_at="2027-01-02T09:00:00Z",
                                      fresh_resume=["rocket"])
        self.view["issue"]["issue_dependencies_summary"] = {"blocked_by": 0}
        self.view["comments"] = []
        result = {
            "kind": "question", "reason": "owner-decision",
            "questions": [{
                "summary": "Какой порядок приоритетов?",
                "options": [
                    {"label": "Ordinal", "effect": "Ручной порядок"},
                    {"label": "Номер", "effect": "Только номер"},
                ],
                "recommendation": "Ordinal",
                "continuation": "Владелец утверждает порядок",
            }],
        }
        version = rc.spec_agent.input_version(
            self.view["issue"], BASE, rc.spec_agent.rules_version())
        rc.spec_agent.record_result(7, version, result, attempt=ATTEMPT["attempt"],
                                    now=100, root=self.root)
        rc.spec_agent.confirm_delivery(7, version, 500, 100, 100, root=self.root)
        # Живой исполнитель не позволяет освободить выдачу.
        self.active["ses_test"] = {}
        self.assertEqual(self.pause_tick(), "waiting-worker")
        self.active.clear()
        self.assertEqual(self.pause_tick(), "suspended")
        rows = []
        current, _ = rc.flow.read_state(self.store, 11, suspended=rows)
        self.assertIsNone(current)
        self.assertEqual(rows[0]["waiting"], {
            "reason": "waiting-owner", "question_id": rc.spec_agent.get(7, root=self.root)["delivery"]["question_id"],
            "question_version": version})
        self.assertIsNone(rows[0]["pause_at"])
        # B независима и выбирается, C зависит от A и ждёт.
        for n, summary in ((8, {"blocked_by": 1}), (10, {"blocked_by": 0})):
            self.views[n] = dict(
                self.view,
                issue=dict(ISSUE, number=n, id=100 + n,
                           issue_dependencies_summary=summary),
                admission=dict(paused=False, fresh=["rocket"], pause_at=None, fresh_resume=[]))
        queue = [self.view["issue"], self.views[8]["issue"], self.views[10]["issue"]]
        rc.gh_issues.run.side_effect = lambda api, cmd, data: (
            queue if cmd == "queue" else self.views.get(data["issue"], self.view))
        self.assertEqual(rc.flow.select(self.api, queue=queue,
                                         held_extra=rc.spec_agent.waiting_issues(root=self.root))[0]["issue"], 10)
        self.assertIn(7, rc.spec_agent.waiting_issues(root=self.root))
        # Пауза или потеря допуска не позволяют вернуть A.
        self.view["admission"].update(paused=True, pause_at="2027-01-02T09:00:00Z")
        self.assertIsNone(rc.restore(self.api, "primary", {}, BASE, self.oc))
        self.view["admission"].update(paused=False, pause_at=None, fresh_resume=[])
        # Неправильная версия ответа не продолжает попытку.
        wrong = {"id": 501, "body": "Ordinal", "created_at": "2027-01-02T10:05:00Z",
                 "user": {"id": rc.spec_agent.OWNER_ID, "login": "saksonovdev", "type": "User"}}
        self.assertIsNone(rc.spec_agent.accept_answer(7, "d" * 64, wrong,
                                                      now=400, root=self.root))
        self.view["comments"] = [wrong]
        self.assertIsNone(rc.restore(self.api, "primary", {}, BASE, self.oc))
        # Действующий ответ возвращает исходную попытку один раз, не создавая вторую.
        accepted = dict(wrong, id=502, body="Ordinal затем номер; P2 по умолчанию")
        rc.spec_agent.accept_answer(7, version, accepted, now=400, root=self.root)
        self.assertEqual(rc.restore(self.api, "primary", {}, BASE, self.oc), "restored")
        self.assertEqual(rc.flow.current_attempt(11, 7), ATTEMPT)
        self.assertRaises(rc.Failure, rc.restore, self.api, "primary", {}, BASE, self.oc)
        texts = []
        base_oc = self.oc

        def capture_oc(method, path, body=None):
            if method == "post":
                texts.append(body["text"])
            return base_oc(method, path, body)

        self.oc = capture_oc
        self.assertEqual(self.pause_tick(), "assign")
        self.assertIn("Ответ владельца по вопросу SpecAgent", texts[0])
        self.assertEqual(self.pause_tick(), "reconcile:assign")
        self.assertEqual(self.prompts, ["/api/session/ses_test/prompt"])

    def test_waiting_owner_updates_after_base_change(self):
        self.paused_worker()
        self.view["admission"].update(paused=False, fresh=["rocket"],
                                      pause_at=None, fresh_resume=[])
        self.view["issue"]["issue_dependencies_summary"] = {"blocked_by": 0}
        self.view["comments"] = []
        result = {
            "kind": "question", "reason": "owner-decision",
            "questions": [{
                "summary": "Какой порядок приоритетов?",
                "options": [
                    {"label": "Ordinal", "effect": "Ручной порядок"},
                    {"label": "Номер", "effect": "Только номер"},
                ],
                "recommendation": "Ordinal",
                "continuation": "Владелец утверждает порядок",
            }],
        }
        v1 = rc.spec_agent.input_version(
            self.view["issue"], BASE, rc.spec_agent.rules_version())
        rc.spec_agent.record_result(7, v1, result, attempt=ATTEMPT["attempt"],
                                    now=100, root=self.root)
        rc.spec_agent.confirm_delivery(7, v1, 500, 100, 100, root=self.root)
        self.assertEqual(self.pause_tick(), "suspended")
        # База продвинулась, пока A ждёт владельца: старый вопрос устарел.
        self.api.main_sha = TIP
        self.replace(rc.flow, "protected_main").return_value = TIP
        v2 = rc.spec_agent.input_version(
            self.view["issue"], TIP, rc.spec_agent.rules_version())
        self.assertNotEqual(v1, v2)
        rc.spec_agent.record_result(7, v2, result, attempt=ATTEMPT["attempt"],
                                    now=200, root=self.root)
        rc.spec_agent.confirm_delivery(7, v2, 600, 200, 200, root=self.root)
        # Без ответа ожидание обновляется на новую версию вопроса, а не зависает.
        self.assertIsNone(rc.restore(self.api, "primary", {}, TIP, self.oc))
        rows = []
        rc.flow.read_state(self.store, 11, suspended=rows)
        self.assertEqual(rows[0]["waiting"]["question_version"], v2)
        self.assertEqual(rows[0]["waiting"]["question_id"],
                         rc.spec_agent.get(7, root=self.root)["delivery"]["question_id"])
        answer = {"id": 601, "body": "Ordinal", "created_at": "2027-01-02T10:05:00Z",
                  "user": {"id": rc.spec_agent.OWNER_ID, "login": "saksonovdev", "type": "User"}}
        rc.spec_agent.accept_answer(7, v2, answer, now=300, root=self.root)
        self.assertEqual(rc.restore(self.api, "primary", {}, TIP, self.oc), "restored")
        self.assertEqual(rc.flow.current_attempt(11, 7), ATTEMPT)

    def test_waiting_owner_restores_after_spec_decision_on_new_base(self):
        self.paused_worker()
        self.view["admission"].update(paused=False, fresh=["rocket"],
                                      pause_at=None, fresh_resume=[])
        self.view["issue"]["issue_dependencies_summary"] = {"blocked_by": 0}
        self.view["comments"] = []
        question = {
            "kind": "question", "reason": "owner-decision",
            "questions": [{
                "summary": "Какой порядок приоритетов?",
                "options": [
                    {"label": "Ordinal", "effect": "Ручной порядок"},
                    {"label": "Номер", "effect": "Только номер"},
                ],
                "recommendation": "Ordinal",
                "continuation": "Владелец утверждает порядок",
            }],
        }
        v1 = rc.spec_agent.input_version(
            self.view["issue"], BASE, rc.spec_agent.rules_version())
        rc.spec_agent.record_result(7, v1, question, attempt=ATTEMPT["attempt"],
                                    now=100, root=self.root)
        rc.spec_agent.confirm_delivery(7, v1, 500, 100, 100, root=self.root)
        self.assertEqual(self.pause_tick(), "suspended")
        self.api.main_sha = TIP
        self.replace(rc.flow, "protected_main").return_value = TIP
        v2 = rc.spec_agent.input_version(
            self.view["issue"], TIP, rc.spec_agent.rules_version())
        decision = {
            "kind": "decision",
            "references": ["обновлённые критерии"],
            "rationale": "Обновлённое решение SpecAgent",
            "constraints": "Границы задачи сохранены",
            "acceptance": ["Критерий после смены базы"],
            "tests": ["Тест нового решения"],
            "rollback": "Откатить изменение",
            "reversible": True,
            "limits": {key: False for key in rc.spec_agent.LIMITS},
        }
        rc.spec_agent.record_result(
            7, v2, decision, attempt=ATTEMPT["attempt"], now=200, root=self.root)
        self.assertEqual(rc.restore(self.api, "primary", {}, TIP, self.oc), "restored")
        self.assertEqual(rc.flow.current_attempt(11, 7), ATTEMPT)
        texts = []
        base_oc = self.oc

        def capture_oc(method, path, body=None):
            if method == "post":
                texts.append(body["text"])
            return base_oc(method, path, body)

        self.oc = capture_oc
        self.assertEqual(rc.reconcile(self.api, ATTEMPT, {}, TIP, self.oc), "assign")
        self.assertIn("Обновлённое решение SpecAgent", texts[0])
        self.assertIn("Критерий после смены базы", texts[0])
        self.assertIn("Тест нового решения", texts[0])
        self.assertEqual(rc.reconcile(self.api, ATTEMPT, {}, TIP, self.oc), "reconcile:assign")

    def test_no_suspend_with_live_worker_unknown_delivery_or_effect(self):
        self.paused_worker()
        self.active["ses_test"] = {}
        self.assertEqual(self.pause_tick(), "waiting-worker")
        self.active.clear()
        self.active["ses_review"] = {}
        self.assertRaises(rc.Failure, self.pause_tick)
        self.active.clear()
        with self.operations() as ops:
            ops.save(sending="a" * 64)
        self.assertRaises(rc.Failure, self.pause_tick)
        with self.operations() as ops:
            ops.save(sending=None)
            ops.begin(dict(command="assign", parent=BASE))
        self.assertRaises(rc.Failure, self.pause_tick)
        self.assertEqual(rc.flow.current_attempt(11, 7), ATTEMPT)
        self.assertFalse(self.prompts)

    def paused_pr(self):
        self.paused_worker()
        payload = self.review_setup()
        self.git.side_effect = self.local
        self.view["issue"]["assignees"] = [self.api.bots["develop"]]
        self.view["pulls"][0]["history"] = [dict(event="labeled", label={"name": "agent:code-review"},
                                                 actor=self.api.bots["develop"])]
        return payload

    def test_suspend_keeps_pr_and_requires_confirmed_push(self):
        self.paused_pr()
        self.assertRaises(rc.Failure, self.pause_tick)
        with self.operations() as ops:
            ops.begin(dict(command="push", sha=HEAD))
            ops.confirm(sha=HEAD)
        self.assertEqual(self.pause_tick(), "suspended")
        self.assertEqual(self.store.snapshot()[0]["suspended"][0]["pr"], 3)
        self.view["admission"].update(paused=False, fresh=["rocket"], fresh_resume=["rocket"])
        self.view.update(linked=[], pulls=[])
        self.assertRaises(rc.Failure, rc.restore, self.api, "primary", {}, BASE, self.oc)
        self.assertEqual(self.store.snapshot()[0]["suspended"][0]["pr"], 3)

    def test_suspend_prepared_review_only_before_publication(self):
        payload = self.paused_pr()
        with self.operations() as ops:
            ops.begin(dict(command="push", sha=HEAD))
            ops.confirm(sha=HEAD)
        admitted = dict(self.view, admission=dict(paused=False, fresh=["rocket"], pause_at=None))
        rc.read_view.side_effect = [admitted, self.view]
        with rc.directory(self.target):
            self.assertRaises(rc.Failure, rc.guarded_write, self.api, "review", payload, rc.gh_pr.run)
            with rc.gh_review.locked(self.api) as journal:
                row = journal.latest(3)
                self.assertEqual(row["status"], "prepared")
        with self.operations() as ops:
            self.assertIsNone(ops.state["intent"])
        original_get = self.api.get
        checks_value = dict(total_count=1, check_runs=[])
        checks_paths = []

        def get_path(path):
            if "check-runs?filter=all" in path:
                checks_paths.append(path)
                return deepcopy(checks_value)
            return original_get(path)

        get_patch = patch.object(self.api, "get", side_effect=get_path)
        get_patch.start()
        self.addCleanup(get_patch.stop)
        self.assertRaises(rc.Failure, self.pause_tick)
        checks_value["check_runs"].append(dict(head_sha=HEAD, external_id=rc.gh_review.external_id(self.api, row)))
        self.assertRaises(rc.Failure, self.pause_tick)
        checks_value = dict(total_count=0, check_runs=[])
        self.api.reviews.append(dict(body=rc.gh_review.marker(row), user=self.api.bots["code-review"]))
        self.assertRaises(rc.Failure, self.pause_tick)
        self.assertEqual(rc.flow.current_attempt(11, 7), ATTEMPT)
        self.api.reviews.clear()
        self.assertEqual(self.pause_tick(), "suspended")
        self.assertTrue(any("filter=all" in path for path in checks_paths))
        self.api.main_sha = TIP
        self.api.pr["base"]["sha"] = TIP
        self.view["pulls"][0]["base_sha"] = TIP
        self.view["admission"].update(paused=False, fresh=["rocket"], fresh_resume=["rocket"])
        self.assertEqual(rc.restore(self.api, "primary", {}, TIP, self.oc), "restored")
        self.assertEqual(self.review_step(TIP), "request-review")
        self.assertFalse(self.api.writes)
        self.assertFalse(self.prompts)

    def test_closed_suspended_issue_does_not_block_tick(self):
        self.paused_worker()
        self.assertEqual(self.pause_tick(), "suspended")
        saved = self.store.snapshot()[0]
        self.view["issue"]["state"] = "closed"
        self.view["admission"].update(paused=False, fresh=["rocket"], fresh_resume=["rocket"])
        candidate = dict(ISSUE, number=8, id=88, issue_dependencies_summary={"blocked_by": 0})

        def read(api, cmd, data):
            if cmd == "queue":
                return [candidate]
            if data["issue"] == 7:
                self.assertIs(data.get("allow_closed"), True)
                return self.view
            self.assertEqual(data["issue"], 8)
            return dict(self.view, issue=candidate)

        rc.gh_issues.run.side_effect = read
        self.replace(workspace, "REPO_ID", 11)
        self.replace(workspace, "binding").return_value = ({}, None)
        notify = self.replace(workspace, "notify")
        self.replace(workspace, "oc").side_effect = AssertionError("Закрытая задача не возобновляется")
        self.assertEqual(workspace.tick(self.api, dict(enabled=True, last_main=BASE), BASE), "spec-requested")
        notify.assert_called_once()
        self.assertEqual(self.store.snapshot()[0], saved)

    def test_route_changed_before_write(self):
        switched = dict(self.view, issue=dict(ISSUE, labels=[{"name": "agent:maintenance"}]))
        self.replace(rc, "read_view").side_effect = [self.view, switched]
        data = dict(issue=7, source="queue", cleared=True, generation=ATTEMPT["attempt"],
                    snapshot=ATTEMPT["snapshot"])
        with rc.directory(self.target), self.assertRaisesRegex(rc.Failure, "Маршрут"):
            rc.guarded_write(self.api, "assign", data, lambda api, *_: api.before_write())
        with self.operations() as ops:
            self.assertIsNone(ops.state["intent"])
            self.assertEqual(ops.state["done"], [])

    def test_maintenance_write_and_recovery_use_own_dispatch(self):
        other = dict(ATTEMPT, issue=8, issue_id=88, attempt="f" * 32)
        active = dict(ATTEMPT, lane="maintenance")
        with self.store.locked() as lock:
            rc.flow.save(self.store, lock, self.store.snapshot()[1], other)
        store = rc.flow.dispatch("maintenance")
        with store.locked() as lock:
            rc.flow.save(store, lock, None, active)
        issue = dict(ISSUE, labels=[{"name": "agent:maintenance"}])
        self.view["issue"] = issue
        view = self.replace(rc, "read_view")
        view.return_value = self.view
        data = dict(issue=7, source="queue", cleared=True, generation=active["attempt"],
                    snapshot=active["snapshot"])
        calls = []

        def lost(api, command, payload):
            api.before_write()
            calls.append(command)
            raise rc.Failure("Нет ответа")

        with self.store.locked(), rc.directory(self.target):
            self.assertRaises(rc.Failure, rc.initialize, active, issue, True)
            Path(".local/config/github-operations/manifest.json").unlink()
            rc.initialize(active, issue, False)
            self.assertRaises(rc.Failure, rc.guarded_write, self.api, "assign",
                              dict(data, generation=other["attempt"]), lost)
            self.assertRaisesRegex(rc.Failure, "Нет ответа", rc.guarded_write, self.api, "assign", data, lost)
            self.assertRaises(rc.Failure, rc.guarded_write, self.api, "assign", data, lost)
        self.assertEqual(calls, ["assign"])
        with rc.locked(active, {}) as ops:
            self.assertEqual(ops.state["intent"]["expected"]["command"], "assign")
        self.assertEqual(rc.flow.current_attempt(11, 8), other)

    def test_base_changed_before_write(self):
        self.replace(rc, "read_view").side_effect = [self.view, dict(self.view, workspace_base=TIP)]
        data = dict(issue=7, source="queue", cleared=True, generation=ATTEMPT["attempt"],
                    snapshot=ATTEMPT["snapshot"])
        with rc.directory(self.target), self.assertRaises(rc.Failure):
            rc.guarded_write(self.api, "assign", data, lambda api, *_: api.before_write())
        with self.operations() as ops:
            self.assertIsNone(ops.state["intent"])

    def test_merge_reservation_survives_restart_and_lost_reply(self):
        base = self.replace(rc.flow, "protected_main")
        base.return_value = BASE
        self.replace(rc.flow, "verify_checkout")
        first = dict(pr=3, sha=HEAD, base_sha=BASE)
        second = dict(pr=4, sha=TREE, base_sha=BASE)
        peer = dict(ATTEMPT, issue=8, attempt="f" * 32, lane="maintenance")
        store = rc.flow.dispatch("maintenance")
        with store.locked() as lock:
            rc.flow.save(store, lock, None, peer)
        rc.reserve_merge(self.api, ATTEMPT, first)
        # Новый процесс видит прежнее намерение даже после продвижения main.
        base.return_value = TIP
        self.assertRaises(rc.Failure, rc.reserve_merge, self.api, peer, dict(second, base_sha=TIP))
        self.assertRaises(rc.Failure, rc.finish_merge, peer, second)
        rc.finish_merge(ATTEMPT, first)
        self.assertRaises(rc.Failure, rc.reserve_merge, self.api, peer, second)
        rc.reserve_merge(self.api, peer, dict(second, base_sha=TIP))
        for row in (ATTEMPT, peer):
            self.assertEqual(rc.flow.current_attempt(11, row["issue"]), row)

    def test_lost_pr_then_request_then_new_base(self):
        pr = self.api.pr
        self.view.update(linked=[3], pulls=[dict(pr=pr, sha=HEAD, base_sha=BASE, reviews=[])])
        self.replace(rc, "remote_head").return_value = HEAD
        self.replace(self.api, "pages").return_value = [pr]
        with self.operations() as ops:
            rc.gh_history.record(self.api, "ai/7", HEAD)
            rc.gh_history.record(self.api, "ai/7", HEAD, issue=7)
            ops.begin(dict(command="assign"))
            ops.confirm()
            ops.begin(dict(command="pr", parent=HEAD, sha=HEAD,
                           metadata=rc.digest(dict(title=pr["title"], body=pr["body"]))))
        with self.operations() as ops, rc.gh_review.locked(self.api) as journal:
            def choose():
                return rc.choose(self.api, ops, self.view, pr["base"]["sha"], journal)

            pr["title"] = "Другая тема"
            self.assertRaises(rc.Failure, choose)
            pr["title"] = "Тема"
            self.assertEqual(choose(), "confirmed")
            self.assertEqual(choose(), "request-review")
            ops.begin(dict(command="request-review", parent=HEAD, sha=HEAD, pr=3, base_sha=BASE))
            self.replace(rc.gh_pr, "requested").return_value = True
            self.assertEqual(choose(), "confirmed")
            self.assertEqual(choose(), "independent-review")
            self.view["pulls"][0]["base_sha"] = pr["base"]["sha"] = TIP
            self.assertEqual(choose(), "request-review")
            ops.begin(dict(command="request-review", parent=HEAD, sha=HEAD, pr=3, base_sha=TIP))
            ops.confirm()
            with patch.object(journal, "latest", return_value=dict(head=HEAD, base=BASE, status="success")):
                self.assertEqual(choose(), "independent-review")
            self.api.pages.return_value = [pr, pr]
            self.assertRaises(rc.Failure, choose)
        self.assertFalse(self.api.writes)

    def test_dirty_worktree_preserved(self):
        dirty = self.target / "unfinished"
        dirty.write_text("Работа")
        self.replace(rc, "remote_head").return_value = None
        self.replace(self.api, "pages").return_value = []
        self.git.side_effect = lambda *a: "?? unfinished" if a[0] == "status" else self.local(*a)
        with self.operations() as ops:
            ops.begin(dict(command="assign"))
            ops.confirm()
            self.assertEqual(rc.choose(self.api, ops, self.view, BASE, None), "inspect-worktree")
        self.assertEqual(dirty.read_text(), "Работа")

    def test_resume_only_once_in_same_session(self):
        self.replace(rc.flow, "protected_main").return_value = BASE
        self.replace(rc.gh_issues, "run").return_value = self.view
        self.replace(self.api, "pages").return_value = []
        self.git.side_effect = lambda *a: BASE if a == ("rev-parse", "HEAD") else self.local(*a)
        calls = []
        session = dict(id="ses_test", title="DevAgent · #7 " + ATTEMPT["attempt"], time={},
                       location=dict(directory=str(self.target)))
        active = {"ses_test": {"type": "running"}}

        def oc(method, path, body=None):
            if method == "get":
                return active if path.endswith("/active") else [session]
            calls.append(path)

        def resume():
            return rc.resume(self.api, ATTEMPT, {}, BASE, oc)

        import diagnostics
        for _ in range(2):
            self.assertEqual(resume(), "waiting-worker")
            self.assertEqual(diagnostics.observe(ATTEMPT, oc, "busy")["worker"]["status"], "busy")
        self.assertFalse(calls)
        active.clear()
        with patch.object(rc.flow, "AUTODEV_RULES", self.target / "missing"):
            self.assertRaisesRegex(rc.Failure, "AutoDev", resume)
        self.assertFalse(calls)
        with self.operations() as ops:
            self.assertIsNone(ops.state.get("sending"))
            self.assertEqual(ops.state["generation"], ATTEMPT["attempt"])
        self.assertEqual(resume(), "assign")
        # Исполнитель остановился и уже получил этот шаг: нужна сверка, не доставка.
        self.assertEqual(resume(), "reconcile:assign")
        self.assertEqual(resume(), "reconcile:assign")
        self.assertEqual(calls, ["/api/session/ses_test/prompt"])
        with self.operations() as ops:
            self.assertNotEqual(ops.state["generation"], ATTEMPT["attempt"])

    def test_lost_commit_push_and_resolution(self):
        ident = "dev[bot] <12+dev[bot]@users.noreply.github.com>"
        self.git.side_effect = lambda *a: (f"{BASE}\n{TREE}\n{ident}\n{ident}" if a[0] == "show"
                                          else self.local(*a))
        with self.operations() as ops:
            ops.begin(dict(command="commit", parent=BASE, tree=TREE))
        with self.operations() as ops:
            self.assertEqual(rc.recover_effect(self.api, ops, self.view, HEAD, None, None, None), "confirmed")
            ops.begin(dict(command="push", parent=HEAD, sha=HEAD, expected=None))
        with self.operations() as ops:
            self.assertRaises(rc.Failure, rc.recover_effect, self.api, ops, self.view, HEAD, BASE, None, None)
            self.assertEqual(rc.recover_effect(self.api, ops, self.view, HEAD, HEAD, None, None), "confirmed")
            rc.gh_history.verify(self.api, "ai/7", [HEAD], published=HEAD, issue=7)
            ops.begin(dict(command="issue-resolve-thread", parent=HEAD, sha=HEAD, pr=3,
                           base_sha=BASE, comment_id=4))
        with self.operations() as ops:
            self.replace(self.api, "get").return_value = {"node_id": "comment"}
            self.replace(rc.gh_pr, "find_thread").return_value = {"isResolved": True}
            self.assertEqual(rc.recover_effect(self.api, ops, self.view, HEAD, HEAD, self.api.pr, None),
                             "confirmed")
        self.assertFalse(self.api.writes)

    def test_push_recovery_before_and_after_history_write(self):
        remote = self.replace(rc, "remote_head")
        self.replace(self.api, "pages").return_value = []
        local = HEAD
        self.git.side_effect = lambda *a: local if a == ("rev-parse", "HEAD") else self.local(*a)
        with self.operations() as ops:
            ops.begin(dict(command="assign"))
            ops.confirm()
        for previous, local, recorded in ((None, HEAD, True), (HEAD, TIP, False), (TIP, TREE, True)):
            with self.subTest(previous=previous), self.operations() as ops:
                remote.return_value = previous
                rc.gh_history.record(self.api, "ai/7", local)
                self.assertEqual(rc.choose(self.api, ops, self.view, BASE, None), "push")
                ops.begin(dict(command="push", parent=local, sha=local, expected=previous))
                remote.return_value = local
                if recorded:
                    rc.gh_history.record(self.api, "ai/7", local, issue=7)
            with self.operations() as ops:
                self.assertEqual(rc.choose(self.api, ops, self.view, BASE, None), "confirmed")
            with self.operations() as ops:
                self.assertEqual(rc.choose(self.api, ops, self.view, BASE, None), "pr")
        with self.operations() as ops:
            ops.begin(dict(command="push", parent=HEAD, sha=HEAD, expected=TIP))
            self.assertRaises(rc.Failure, rc.recover_effect, self.api, ops, self.view, HEAD, HEAD, None, None)
            rc.gh_history.verify(self.api, "ai/7", [TREE], published=TREE, issue=7)
        self.assertFalse(self.api.writes)

    def review_setup(self):
        self.view.update(linked=[3], pulls=[dict(pr=self.api.pr, sha=HEAD, base_sha=BASE,
                                                reviews=self.api.reviews, history=[])])
        self.replace(rc, "read_view").return_value = self.view
        self.replace(rc, "remote_head").return_value = HEAD
        pages = self.api.pages
        self.api.pages = lambda path: [self.api.pr] if path.endswith("pulls?state=open") else pages(path)
        with self.operations() as ops:
            rc.gh_history.record(self.api, "ai/7", HEAD)
            rc.gh_history.record(self.api, "ai/7", HEAD, issue=7)
            for command in ("assign", "pr", "request-review"):
                ops.begin(dict(command=command, sha=HEAD, base_sha=BASE))
                ops.confirm(pr=3)
        send = self.api.send

        def guarded(*args, **kwargs):
            self.api.before_write()
            return send(*args, **kwargs)

        self.api.send = guarded
        return dict(DATA, generation=ATTEMPT["attempt"], source="queue", issue=7,
                    snapshot=self.view["snapshot"])

    def review_step(self, base=BASE):
        with self.operations() as ops, rc.gh_review.locked(self.api) as journal:
            return rc.choose(self.api, ops, self.view, base, journal)

    def test_choose_ci_on_push_and_pull_request(self):
        payload = self.review_setup()
        with rc.directory(self.target):
            rc.guarded_write(self.api, "review", payload, rc.gh_pr.run)
        self.replace(rc.gh_pr, "graphql_pull").return_value = dict(
            headRefOid=HEAD, baseRefOid=BASE,
            reviewThreads=dict(pageInfo={"hasNextPage": False}, nodes=[], totalCount=0))
        checks = self.replace(rc, "runs")
        original_get = self.api.get
        actions_value = [None]
        action_paths = []

        def get_path(path):
            if "/actions/runs?" in path:
                action_paths.append(path)
                return deepcopy(actions_value[0])
            return original_get(path)

        get_patch = patch.object(self.api, "get", side_effect=get_path)
        get_patch.start()
        self.addCleanup(get_patch.stop)
        jobs, workflows = [], []
        checks.return_value = self.api.runs.copy()
        self.assertEqual(self.review_step(), "waiting-ci")
        for i, event in enumerate(("push", "pull_request"), 1):
            jobs.append(dict(id=i, name="lint", head_sha=HEAD, status="completed", conclusion="success",
                             app={"id": 15368}, check_suite={"id": 10+i},
                             details_url=f"https://github.com/example/work/actions/runs/{20+i}/job/{i}"))
            workflows.append(dict(id=20+i, check_suite_id=10+i, path=".github/workflows/ci.yml",
                                  event=event, head_sha=HEAD, head_branch="ai/7", status="completed",
                                  conclusion="success", head_repository={"id": 11}, repository={"id": 11},
                                  pull_requests=[{"number": 3}]))
            checks.return_value = [*self.api.runs, *jobs]
            actions_value[0] = dict(total_count=i, workflow_runs=workflows)
            self.assertEqual(self.review_step(), "merge")
        self.assertEqual(action_paths[-1],
                         f"/repos/example/work/actions/runs?head_sha={HEAD}&per_page=100")
        for job, workflow in zip(jobs, workflows):
            tests = dict(job, id=job["id"] + 100, name="tests")
            checks.return_value.append(tests)
            with patch.dict(tests, status="in_progress", conclusion=None):
                self.assertEqual(self.review_step(), "waiting-ci")
            with patch.dict(tests, conclusion="failure"):
                self.assertEqual(self.review_step(), "fix-ci")
            checks.return_value.pop()
            with patch.dict(job, status="in_progress", conclusion=None):
                self.assertEqual(self.review_step(), "waiting-ci")
            with patch.dict(job, conclusion="failure"), patch.dict(workflow, conclusion="failure"):
                self.assertEqual(self.review_step(), "fix-ci")
            with patch.dict(job, app={"id": 99}):
                self.assertRaises(rc.Failure, self.review_step)
        for obj, change in ((jobs[1], dict(id=1)), (jobs[1], dict(check_suite={"id": 11})),
                            (jobs[1], dict(head_sha=BASE)), (workflows[1], dict(event="push")),
                            (workflows[1], dict(pull_requests=[{"number": 4}])),
                            (workflows[0], dict(conclusion="failure")),
                            (actions_value[0], dict(total_count=3))):
            with patch.dict(obj, change):
                self.assertRaises(rc.Failure, self.review_step)
        checks.return_value.append(dict(self.api.runs[0], id=999))
        self.assertRaises(rc.Failure, self.review_step)
        self.assertEqual(len(self.api.writes), 3)

    def test_review_interruption_before_first_post(self):
        payload = self.review_setup()
        with rc.directory(self.target):
            rc.read_view.side_effect = [self.view, rc.Failure("Сбой чтения")]
            self.assertRaises(rc.Failure, rc.guarded_write, self.api, "review", payload, rc.gh_pr.run)
            rc.read_view.side_effect = None
            with rc.gh_review.locked(self.api) as journal:
                self.assertEqual(journal.latest(3)["status"], "prepared")
        self.assertFalse(self.api.writes)
        self.assertEqual(self.review_step(), "independent-review")
        with rc.directory(self.target):
            rc.guarded_write(self.api, "review", payload, rc.gh_pr.run)
        self.assertEqual(len(self.api.reviews), 1)
        self.assertEqual(len(self.api.runs), 1)

    def test_resume_once_per_prepared_review(self):
        payload = self.review_setup()
        self.replace(rc.flow, "protected_main").return_value = BASE
        self.replace(rc.gh_issues, "run").return_value = self.view
        session = dict(id="ses_test", title="queue #7 " + ATTEMPT["attempt"], time={},
                       location=dict(directory=str(self.target)))
        deliveries = []

        def oc(method, path, body=None):
            if method == "get":
                return {} if path.endswith("/active") else [session]
            deliveries.append(body["text"])

        def resume():
            return rc.resume(self.api, ATTEMPT, {}, BASE, oc)

        self.assertEqual(resume(), "independent-review")
        with self.operations() as ops:
            payload["generation"] = ops.state["generation"]
        with rc.directory(self.target):
            rc.read_view.side_effect = [self.view, rc.Failure("Сбой чтения")]
            self.assertRaises(rc.Failure, rc.guarded_write, self.api, "review", payload, rc.gh_pr.run)
            rc.read_view.side_effect = None
        self.assertEqual(resume(), "independent-review")
        self.assertEqual(resume(), "reconcile:independent-review")
        self.assertEqual(len(deliveries), 2)
        with self.operations() as ops:
            generation = ops.state["generation"]
        self.assertNotEqual(payload["generation"], generation)
        self.assertIn("generation=" + generation, deliveries[-1])
        with rc.directory(self.target):
            self.assertRaises(rc.Failure, rc.guarded_write, self.api, "review", payload, rc.gh_pr.run)
            self.assertFalse(self.api.writes)
            rc.guarded_write(self.api, "review", dict(payload, generation=generation), rc.gh_pr.run)
        self.assertEqual(len(self.api.reviews), 1)

    def test_check_without_review_needs_independent_review(self):
        payload = self.review_setup()
        self.api.lose = "/repos/example/work/check-runs"
        with rc.directory(self.target):
            self.assertRaises(rc.Failure, rc.guarded_write, self.api, "review", payload, rc.gh_pr.run)
        self.assertEqual(self.review_step(), "recover-review")
        self.api.lose = None
        with rc.directory(self.target):
            result = rc.guarded_write(self.api, "review", payload, rc.gh_pr.run)
            self.assertEqual(result["status"], "failure")
        self.assertEqual(len(self.api.writes), 2)
        self.assertFalse(self.api.reviews)
        self.assertEqual(self.review_step(), "independent-review")
        with rc.directory(self.target):
            rc.guarded_write(self.api, "review", payload, rc.gh_pr.run)
        self.assertEqual(len(self.api.reviews), 1)
        self.assertEqual(len(self.api.runs), 2)

    def emergency_setup(self, base=TIP, event="REQUEST_CHANGES"):
        payload = dict(self.review_setup(), event=event)
        # Состояние старого CLI: итог сохранён, но PATCH не подтверждён.
        self.api.lose = "/repos/example/work/check-runs/100"
        with rc.directory(self.target):
            self.assertRaisesRegex(rc.Failure, "Нет ответа", rc.guarded_write,
                                   self.api, "review", payload, rc.gh_pr.run)
        self.api.runs[0].update(status="in_progress", conclusion=None)
        self.api.lose = None
        self.api.writes.clear()
        self.api.owner_id = 88
        self.api.pr["base"]["sha"] = base
        discussion = self.view["pulls"][0]
        discussion["base_sha"] = base
        now = datetime.now(timezone.utc) - timedelta(minutes=1)
        created = now.strftime("%Y-%m-%dT%H:%M:%SZ")
        self.api.reviews[0]["submitted_at"] = (now - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        discussion["comments"] = [dict(id=55, user=dict(id=88, type="User"),
                                       created_at=created, updated_at=created,
                                       body=f"/ai-toolchain fail-review 11 7 3 200 100 {HEAD} {BASE} {base}")]
        self.replace(rc.flow, "protected_main").return_value = base
        self.replace(rc.flow, "verify_checkout")
        self.ancestry = self.replace(review_recovery, "_git")
        payload.pop("body")
        return dict(payload, failure_comment=55, review_base=BASE, base_sha=base)

    def emergency(self, payload):
        with rc.directory(self.target):
            return rc.guarded_write(self.api, "review", payload, rc.gh_pr.run)

    def test_retire_approval_requires_evidence(self):
        payload = self.emergency_setup(TIP, "APPROVE")
        discussion = self.view["pulls"][0]
        for obj, change in (
                (discussion, dict(comments=[])), (discussion, dict(reviews=self.api.reviews * 2)),
                (self.view["admission"], dict(fresh=[])), (payload, dict(event="REQUEST_CHANGES")),
                (self.api.runs[0], dict(external_id="other")),
                (self.api.runs[0], dict(status="completed", conclusion="success")),
                (self.api.runs[0], dict(status="completed", conclusion="failure")),
                (self.api.reviews[0], dict(state="DISMISSED"))):
            with self.subTest(change=change), patch.dict(obj, change):
                self.assertRaises(rc.Failure, self.emergency, payload)
        self.assertFalse(self.api.writes)

    def test_retire_approval_lost_response(self):
        payload = self.emergency_setup(BASE, "APPROVE")
        self.api.lose = "/repos/example/work/check-runs/100"
        self.assertRaisesRegex(rc.Failure, "Нет ответа", self.emergency, payload)
        with patch.dict(self.api.runs[0], status="in_progress", conclusion=None):
            self.assertRaises(rc.Failure, self.emergency, payload)
        normal = dict(DATA, generation=ATTEMPT["attempt"], source="queue", issue=7,
                      snapshot=self.view["snapshot"])
        with patch.dict(self.api.runs[0], conclusion="success"):
            self.assertRaises(rc.Failure, self.emergency, normal)
        self.assertEqual(self.emergency(payload)["status"], "failure")
        self.assertEqual(self.review_step(), "fix-review")
        self.assertRaisesRegex(rc.Failure, "Обновите ветку", self.emergency, normal)
        with self.operations(), rc.gh_review.locked(self.api) as journal:
            self.assertRaises(rc.Failure, rc.review_evidence, self.api, journal, normal, self.api.runs)
        self.assertEqual(len(self.api.writes), 1)
        self.assertEqual(len(self.api.reviews), 1)

    def test_retire_approval_interrupted_old_snapshot(self):
        payload = self.emergency_setup(TIP, "APPROVE")
        self.api.pr["base"]["sha"] = self.view["pulls"][0]["base_sha"] = BASE
        with patch.object(rc.Operations, "confirm", side_effect=rc.Failure("Прерывание")):
            self.assertRaisesRegex(rc.Failure, "Прерывание", self.emergency, payload)
        self.replace(rc, "runs").return_value = self.api.runs
        with patch.object(review_recovery, "audit_store") as audit:
            audit.return_value.snapshot.return_value = (None, None)
            self.assertRaises(rc.Failure, self.review_step, TIP)
        self.assertEqual(self.review_step(TIP), "confirmed")
        self.assertEqual(self.review_step(TIP), "fix-review")
        self.assertEqual(self.api.runs[0]["conclusion"], "failure")
        self.assertEqual(len(self.api.writes), 1)
        self.assertEqual(len(self.api.reviews), 1)

    def old_snapshot(self):
        payload = self.emergency_setup(TIP)
        # GitHub: base.sha остаётся прежней, refs/heads/main уже продвинулась.
        self.api.pr["base"]["sha"] = self.view["pulls"][0]["base_sha"] = BASE
        return payload

    def test_old_snapshot_lost_response_and_fix(self):
        payload = self.old_snapshot()
        self.api.lose = "/repos/example/work/check-runs/100"
        self.assertRaisesRegex(rc.Failure, "Нет ответа", self.emergency, payload)
        self.view["pulls"][0]["comments"].clear()
        self.assertEqual(self.emergency(payload)["status"], "failure")
        self.assertEqual(self.review_step(TIP), "fix-review")
        self.assertEqual(len(self.api.writes), 1)
        self.assertEqual(len(self.api.reviews), 1)
        with patch.dict(self.api.pr["base"], sha=TREE), patch.dict(self.view["pulls"][0], base_sha=TREE):
            self.assertRaises(rc.Failure, self.review_step, TIP)
        with self.operations() as ops, rc.gh_review.locked(self.api) as journal:
            with patch.dict(journal.latest(3), status="success", event="APPROVE", conclusion="success"):
                self.assertRaises(rc.Failure, rc.choose, self.api, ops, self.view, TIP, journal)

    def test_old_snapshot_scheduler_requires_audit(self):
        payload = self.old_snapshot()
        with patch.object(rc.Operations, "confirm", side_effect=rc.Failure("Прерывание")):
            self.assertRaisesRegex(rc.Failure, "Прерывание", self.emergency, payload)
        self.replace(rc, "runs").return_value = self.api.runs
        with patch.object(review_recovery, "audit_store") as audit:
            audit.return_value.snapshot.return_value = (None, None)
            self.assertRaises(rc.Failure, self.review_step, TIP)
        self.assertEqual(self.review_step(TIP), "confirmed")
        self.assertEqual(self.review_step(TIP), "fix-review")
        self.assertEqual(len(self.api.writes), 1)

    def test_old_snapshot_rejects_mismatch_before_patch(self):
        payload = self.old_snapshot()
        self.assertRaises(rc.Failure, self.emergency, dict(payload, base_sha=BASE))
        with patch.dict(self.api.pr["base"], sha=TREE), patch.dict(self.view["pulls"][0], base_sha=TREE):
            self.assertRaises(rc.Failure, self.emergency, payload)
        with patch.dict(self.api.pr["base"], sha=TIP):
            self.assertRaises(rc.Failure, self.emergency, payload)
        with patch.dict(self.api.pr["head"], sha=TREE):
            self.assertRaises(rc.Failure, self.emergency, payload)
        rc.flow.protected_main.side_effect = [TIP, TREE]
        self.assertRaises(rc.Failure, self.emergency, payload)
        self.assertFalse(self.api.writes)

    def test_emergency_advanced_base_requires_fixes(self):
        payload = self.emergency_setup()
        self.assertEqual(self.emergency(payload)["status"], "failure")
        self.ancestry.assert_called_with("merge-base", "--is-ancestor", BASE, TIP, cwd=self.root)
        self.assertEqual(self.api.writes, [("PATCH", "/repos/example/work/check-runs/100")])
        self.assertEqual(self.api.runs[0]["conclusion"], "failure")
        self.assertEqual(len(self.api.reviews), 1)
        with self.operations() as ops, rc.gh_review.locked(self.api) as journal:
            audit = rc.Store("review-failure-11-100").snapshot()[0]
            self.assertEqual(audit["review"]["status"], "pending")
            self.assertEqual(audit["operations"]["intent"]["expected"]["base_sha"], BASE)
            self.assertEqual(audit["comment"], 55)
            self.assertEqual(rc.choose(self.api, ops, self.view, TIP, journal), "fix-review")
        self.assertRaises(rc.Failure, self.emergency, payload)
        self.assertEqual(len(self.api.writes), 1)
        self.assertEqual(rc.flow.read_state(self.store, 11)[0], ATTEMPT)

    def test_emergency_owner_and_target(self):
        payload = self.emergency_setup()
        discussion = self.view["pulls"][0]
        comment = discussion["comments"][0]
        for obj, change in (
                (comment["user"], dict(id=89)), (comment["user"], dict(type="Bot")),
                (comment, dict(body=comment["body"] + " ")), (comment, dict(updated_at="edited")),
                (comment, dict(created_at="2000-01-01T00:00:00Z", updated_at="2000-01-01T00:00:00Z")),
                (discussion, dict(comments=[])), (discussion, dict(reviews=self.api.reviews * 2)),
                (self.view["admission"], dict(paused=True)), (self.view["admission"], dict(fresh=[])),
                (self.api.runs[0], dict(app=dict(id=99))), (self.api.runs[0], dict(external_id="other")),
                (self.api.pr["head"], dict(sha=TREE)), (self.api.reviews[0], dict(state="DISMISSED")),
                (payload, dict(event="APPROVE")), (payload, dict(failure_comment=54)),
                (payload, dict(review_base=TIP)), (payload, dict(generation="0" * 32))):
            with self.subTest(change=change), patch.dict(obj, change):
                self.assertRaises(rc.Failure, self.emergency, payload)
        self.ancestry.side_effect = rc.Failure("Базы расходятся")
        self.assertRaisesRegex(rc.Failure, "Базы расходятся", self.emergency, payload)
        self.assertFalse(self.api.writes)

    def test_emergency_guard_rechecks_before_audit(self):
        payload = self.emergency_setup(BASE)
        changed = deepcopy(self.view)
        changed["pulls"][0]["comments"].clear()
        rc.read_view.side_effect = [self.view, changed]
        self.assertRaises(rc.Failure, self.emergency, payload)
        self.assertFalse(self.api.writes)
        rc.read_view.side_effect = None
        self.assertEqual(self.emergency(payload)["status"], "failure")
        self.ancestry.assert_not_called()

    def test_emergency_uncertain_never_repeats(self):
        payload = self.emergency_setup()
        self.api.lose = "/repos/example/work/check-runs/100"
        self.assertRaisesRegex(rc.Failure, "Нет ответа", self.emergency, payload)
        with patch.dict(self.api.runs[0], status="in_progress", conclusion=None):
            self.assertRaisesRegex(rc.Failure, "без повтора", self.emergency, payload)
        self.view["pulls"][0]["comments"].clear()
        self.assertRaises(rc.Failure, self.emergency, dict(payload, failure_comment=56))
        self.assertEqual(self.emergency(payload)["status"], "failure")
        self.assertEqual(len(self.api.writes), 1)

    def test_emergency_lost_response_then_second_advance(self):
        payload = self.emergency_setup(TIP)
        self.api.lose = "/repos/example/work/check-runs/100"
        self.assertRaisesRegex(rc.Failure, "Нет ответа", self.emergency, payload)
        self.view["pulls"][0]["comments"].clear()
        self.api.pr["base"]["sha"] = self.view["pulls"][0]["base_sha"] = TREE
        rc.flow.protected_main.return_value = payload["base_sha"] = TREE

        def unrelated(*args, **kwargs):
            if args[-2:] == (TIP, TREE):
                raise rc.Failure("База разрешения не была предком")

        self.ancestry.side_effect = unrelated
        self.assertRaisesRegex(rc.Failure, "не была предком", self.emergency, payload)
        self.ancestry.side_effect = None
        self.assertEqual(self.emergency(payload)["status"], "failure")
        self.assertEqual(self.review_step(TREE), "fix-review")
        self.assertEqual(len(self.api.writes), 1)

    def test_emergency_scheduler_after_base_advance(self):
        payload = self.emergency_setup(TIP)
        with patch.object(rc.Operations, "confirm", side_effect=rc.Failure("Прерывание")):
            self.assertRaisesRegex(rc.Failure, "Прерывание", self.emergency, payload)
        checks = self.replace(rc, "runs")
        checks.return_value = [dict(self.api.runs[0], conclusion="success")]
        self.assertRaises(rc.Failure, self.review_step, TIP)
        checks.return_value = self.api.runs
        with patch.object(review_recovery, "audit_store") as audit:
            audit.return_value.snapshot.return_value = (None, None)
            self.assertRaises(rc.Failure, self.review_step, TIP)
        self.ancestry.side_effect = rc.Failure("Базы расходятся")
        self.assertRaisesRegex(rc.Failure, "Базы расходятся", self.review_step, TIP)
        self.ancestry.side_effect = None
        self.assertEqual(self.review_step(TIP), "confirmed")
        self.assertEqual(self.review_step(TIP), "fix-review")
        self.assertEqual(len(self.api.writes), 1)

    def test_emergency_interrupted_after_journal(self):
        payload = self.emergency_setup(BASE)
        with patch.object(rc.Operations, "confirm", side_effect=rc.Failure("Прерывание")):
            self.assertRaisesRegex(rc.Failure, "Прерывание", self.emergency, payload)
        self.view["pulls"][0]["comments"].clear()
        self.assertEqual(self.emergency(payload)["status"], "failure")
        self.assertEqual(len(self.api.writes), 1)
        self.assertEqual(self.review_step(), "fix-review")

    def test_emergency_scheduler_preserves_failed_review(self):
        payload = self.emergency_setup(BASE)
        with patch.object(rc.Operations, "confirm", side_effect=rc.Failure("Прерывание")):
            self.assertRaisesRegex(rc.Failure, "Прерывание", self.emergency, payload)
        self.replace(rc, "runs").return_value = self.api.runs
        self.assertEqual(self.review_step(), "confirmed")
        with self.operations() as ops:
            self.assertEqual(ops.state["done"][-1]["proof"]["failed_review"], 200)
        self.assertEqual(self.review_step(), "fix-review")
        self.assertEqual(len(self.api.writes), 1)

    def test_emergency_conflicting_review_blocks_both_paths(self):
        payload = self.emergency_setup(TIP)
        with patch.object(rc.Operations, "confirm", side_effect=rc.Failure("Прерывание")):
            self.assertRaisesRegex(rc.Failure, "Прерывание", self.emergency, payload)
        self.replace(rc, "runs").return_value = self.api.runs
        self.api.reviews.append(dict(self.api.reviews[0], id=201, state="APPROVED"))
        self.assertRaises(rc.Failure, self.emergency, payload)
        self.assertRaises(rc.Failure, self.review_step, TIP)
        with self.operations() as ops:
            self.assertIsNotNone(ops.state["intent"])
        self.assertEqual(len(self.api.writes), 1)

    def test_emergency_same_base_requires_failed_run(self):
        payload = self.emergency_setup(BASE)
        with patch.object(rc.Operations, "confirm", side_effect=rc.Failure("Прерывание")):
            self.assertRaisesRegex(rc.Failure, "Прерывание", self.emergency, payload)
        checks = self.replace(rc, "runs")
        checks.return_value = [dict(self.api.runs[0], conclusion="success")]
        self.assertRaises(rc.Failure, self.review_step)
        checks.assert_called_once_with(self.api, HEAD)
        checks.return_value = self.api.runs
        self.assertEqual(self.review_step(), "confirmed")
        self.assertEqual(len(self.api.writes), 1)

    def test_emergency_completed_read_only(self):
        payload = self.emergency_setup()
        self.api.runs[0].update(status="completed", conclusion="success")
        self.assertRaises(rc.Failure, self.emergency, payload)
        self.api.runs[0]["conclusion"] = "failure"
        self.assertEqual(self.emergency(payload)["status"], "failure")
        self.assertFalse(self.api.writes)

    def test_emergency_requires_audit_before_network(self):
        payload = self.emergency_setup()
        with patch.object(rc.flow, "save", side_effect=rc.Failure("Нет места")):
            self.assertRaisesRegex(rc.Failure, "Нет места", self.emergency, payload)
        self.assertFalse(self.api.writes)

    def test_lost_approval_only_finishes_matching_run(self):
        self.api.lose = "/repos/example/work/pulls/3/reviews"
        with self.operations() as ops:
            ops.begin(dict(command="pr", sha=HEAD))
            ops.confirm(pr=3)
            self.assertRaises(rc.Failure, rc.gh_pr.run, self.api, "review", DATA)
            with rc.gh_review.locked(self.api) as journal:
                row = journal.latest(3)
                ops.begin(dict(command="review", parent=HEAD, sha=HEAD, pr=3,
                               base_sha=BASE, event="APPROVE", review_attempt=row["attempt"]))
        with self.operations() as ops, rc.gh_review.locked(self.api) as journal:
            self.assertEqual(rc.recover_effect(self.api, ops, self.view, HEAD, HEAD, self.api.pr, journal),
                             "recover-review")
        self.view.update(linked=[3], pulls=[dict(pr=self.api.pr, sha=HEAD, base_sha=BASE,
                                                reviews=self.api.reviews)])
        self.replace(rc, "read_view").return_value = self.view
        payload = dict(DATA, generation=ATTEMPT["attempt"], source="queue", issue=7,
                       snapshot=self.view["snapshot"])
        with rc.directory(self.target):
            result = rc.guarded_write(self.api, "review", payload, rc.gh_pr.run)
            self.assertEqual(result["status"], "success")
            self.assertRaises(rc.Failure, rc.guarded_write, self.api, "review", payload, rc.gh_pr.run)
        self.assertEqual(len(self.api.reviews), 1)
        self.assertEqual(len(self.api.writes), 3)
        self.assertEqual(self.api.runs[0]["conclusion"], "success")

    def refused_completion(self, payload):
        """Четвёртое чтение — проверка прав перед PATCH после публикации отзыва."""
        with rc.directory(self.target):
            rc.read_view.side_effect = [self.view, self.view, self.view, rc.Failure("Сбой чтения")]
            self.assertRaisesRegex(rc.Failure, "Сбой чтения", rc.guarded_write,
                                   self.api, "review", payload, rc.gh_pr.run)
        rc.read_view.side_effect = None

    def test_refused_completion_recovers_once(self):
        payload = self.review_setup()
        self.refused_completion(payload)
        with rc.directory(self.target), rc.gh_review.locked(self.api) as journal:
            row = journal.latest(3)
            self.assertEqual((row["status"], row["conclusion"]), ("finishing", "success"))
        self.assertEqual((len(self.api.runs), len(self.api.reviews), len(self.api.writes)),
                         (1, 1, 2))
        self.assertEqual((self.api.runs[0]["status"], self.api.runs[0]["conclusion"]),
                         ("in_progress", None))
        with self.operations() as ops, rc.gh_review.locked(self.api) as journal:
            self.assertIsNotNone(ops.state["intent"])
            self.assertEqual(rc.recover_effect(self.api, ops, self.view, HEAD, HEAD,
                                               self.api.pr, journal), "recover-review")
        with rc.directory(self.target):
            result = rc.guarded_write(self.api, "review", payload, rc.gh_pr.run)
            self.assertEqual(result, {"pr": 3, "status": "success", "recovered": True})
        self.assertEqual(len(self.api.writes), 3)
        self.assertEqual(self.api.writes[-1], ("PATCH", "/repos/example/work/check-runs/100"))
        self.assertEqual((len(self.api.runs), len(self.api.reviews)), (1, 1))
        self.assertEqual(self.api.runs[0]["conclusion"], "success")
        with self.operations() as ops:
            self.assertIsNone(ops.state["intent"])
            self.assertEqual(ops.state["done"][-1]["expected"]["command"], "review")

    def moved_pull(self, *, head=HEAD, base=BASE):
        payload = self.review_setup()
        self.refused_completion(payload)
        rc.remote_head.return_value = head
        self.api.main_sha = base
        self.api.pr["head"]["sha"] = head
        self.api.pr["base"]["sha"] = base
        self.view["pulls"][0].update(sha=head, base_sha=base)
        self.view["snapshot"] = "e" * 64
        return dict(payload, sha=head, base_sha=base, snapshot=self.view["snapshot"])

    def check_moved_pull(self, payload):
        self.assertEqual(self.review_step(payload["base_sha"]), "recover-review")
        with rc.directory(self.target):
            stale = dict(payload, sha=HEAD, base_sha=BASE)
            self.assertRaises(rc.Failure, rc.guarded_write, self.api, "review", stale, rc.gh_pr.run)
            self.assertEqual(len(self.api.writes), 2)
            result = rc.guarded_write(self.api, "review", payload, rc.gh_pr.run)
        self.assertEqual(result, {"pr": 3, "status": "failure", "recovered": True})
        self.assertEqual(self.api.writes[2:], [("PATCH", "/repos/example/work/check-runs/100")])
        self.assertEqual((len(self.api.runs), len(self.api.reviews)), (1, 1))
        self.assertEqual(self.api.runs[0]["conclusion"], "failure")
        with self.operations() as ops:
            self.assertIsNone(ops.state["intent"])
            self.assertEqual((ops.last("review")["sha"], ops.last("review")["base_sha"]), (HEAD, BASE))

    def test_finishing_after_pull_base_changed(self):
        self.check_moved_pull(self.moved_pull(base=TIP))

    def test_finishing_after_pull_head_changed(self):
        self.check_moved_pull(self.moved_pull(head=TIP))

    def test_finishing_when_pull_still_shows_old_base(self):
        payload = self.moved_pull()
        self.api.main_sha = TIP
        self.assertEqual(self.review_step(TIP), "recover-review")
        with rc.directory(self.target):
            result = rc.guarded_write(self.api, "review", payload, rc.gh_pr.run)
        self.assertEqual(result["status"], "failure")
        self.assertEqual(self.api.writes[2:], [("PATCH", "/repos/example/work/check-runs/100")])
        with self.operations() as ops:
            self.assertIsNone(ops.state["intent"])

    def test_moved_pull_requires_original_attempt(self):
        payload = self.moved_pull(base=TIP)
        with self.operations(), rc.gh_review.locked(self.api) as journal:
            journal.save(dict(journal.latest(3), attempt="f" * 32))
        self.assertRaises(rc.Failure, self.review_step, TIP)
        with rc.directory(self.target):
            self.assertRaises(rc.Failure, rc.guarded_write, self.api, "review", payload, rc.gh_pr.run)
        self.assertEqual(len(self.api.writes), 2)

    def test_moved_pull_requires_admission_before_patch(self):
        payload = self.moved_pull(head=TIP)
        paused = deepcopy(self.view)
        paused["admission"]["paused"] = True
        rc.read_view.side_effect = [self.view, paused]
        with rc.directory(self.target):
            self.assertRaisesRegex(rc.Failure, "допуск", rc.guarded_write,
                                   self.api, "review", payload, rc.gh_pr.run)
        self.assertEqual(len(self.api.writes), 2)
        self.assertEqual(self.review_step(), "recover-review")

    def test_moved_pull_never_retries_pending_patch(self):
        payload = self.moved_pull(head=TIP)
        with self.operations(), rc.gh_review.locked(self.api) as journal:
            journal.save(dict(journal.latest(3), status="pending"))
        self.assertRaises(rc.Failure, self.review_step)
        with rc.directory(self.target):
            self.assertRaises(rc.Failure, rc.guarded_write, self.api, "review", payload, rc.gh_pr.run)
        self.assertEqual(len(self.api.writes), 2)

    def test_finishing_without_intent_never_publishes_twice(self):
        payload = self.review_setup()
        self.refused_completion(payload)
        with self.operations() as ops:
            ops.save(intent=None)
        self.assertRaisesRegex(rc.Failure, "Результат записи неизвестен", self.review_step)
        with rc.directory(self.target):
            self.assertRaises(rc.Failure, rc.guarded_write,
                              self.api, "review", payload, rc.gh_pr.run)
        self.assertEqual(len(self.api.writes), 2)
        self.assertEqual(len(self.api.reviews), 1)
        with rc.directory(self.target), rc.gh_review.locked(self.api) as journal:
            self.assertEqual(journal.latest(3)["status"], "finishing")

    def test_resume_reports_stopped_reviewer(self):
        payload = self.review_setup()
        self.replace(rc.flow, "protected_main").return_value = BASE
        self.replace(rc.gh_issues, "run").return_value = self.view
        session = dict(id="ses_test", title="queue #7 " + ATTEMPT["attempt"], time={},
                       location=dict(directory=str(self.target)))
        deliveries = []

        def oc(method, path, body=None):
            if method == "get":
                return {} if path.endswith("/active") else [session]
            deliveries.append(body["text"])

        def resume():
            return rc.resume(self.api, ATTEMPT, {}, BASE, oc)

        self.refused_completion(payload)
        self.assertEqual(resume(), "recover-review")
        self.assertIn("Шаг: recover-review", deliveries[-1])
        self.assertIn("docs/agents/autodev.md", deliveries[-1])
        self.assertIn("Личный gh запрещён", deliveries[-1])
        session["title"] = "DevAgent · " + session["title"]
        # Ревьюер снова остановился на том же состоянии: повторной доставки нет.
        with self.operations() as ops:
            payload["generation"] = ops.state["generation"]
        with rc.directory(self.target):
            rc.read_view.side_effect = [self.view, rc.Failure("Сбой чтения")]
            self.assertRaisesRegex(rc.Failure, "Сбой чтения", rc.guarded_write,
                                   self.api, "review", payload, rc.gh_pr.run)
        rc.read_view.side_effect = None
        self.assertEqual(resume(), "reconcile:recover-review")
        self.assertEqual(resume(), "reconcile:recover-review")
        self.assertEqual(len(deliveries), 1)
        self.assertEqual(len(self.api.reviews), 1)
        # Доказательства изменились: действие выбирается заново и доставляется один раз.
        self.view["snapshot"] = "e" * 64
        self.assertEqual(resume(), "recover-review")
        self.assertEqual(len(deliveries), 2)

    def test_resume_delivers_once_per_review_state(self):
        payload = self.review_setup()
        self.replace(rc.flow, "protected_main").return_value = BASE
        self.replace(rc.gh_issues, "run").return_value = self.view
        session = dict(id="ses_test", title="queue #7 " + ATTEMPT["attempt"], time={},
                       location=dict(directory=str(self.target)))
        deliveries = []

        def oc(method, path, body=None):
            if method == "get":
                return {} if path.endswith("/active") else [session]
            deliveries.append(body["text"])

        def resume():
            return rc.resume(self.api, ATTEMPT, {}, BASE, oc)

        self.refused_completion(payload)
        self.assertEqual(resume(), "recover-review")
        self.assertEqual(resume(), "reconcile:recover-review")
        # Состояние попытки изменилось без смены снимка: одна новая доставка.
        with rc.directory(self.target), rc.gh_review.locked(self.api) as journal:
            journal.save(dict(journal.latest(3), status="pending"))
        self.assertEqual(resume(), "recover-review")
        self.assertEqual(resume(), "reconcile:recover-review")
        self.assertEqual(len(deliveries), 2)

    def test_late_merge_after_dispatcher_exit(self):
        # Выдача уже сохранена, исходный процесс освободил блокировку.
        with self.operations() as ops:
            rc.gh_pr.run(self.api, "review", DATA)
            rc.gh_history.record(self.api, "ai/7", HEAD)
            rc.gh_history.record(self.api, "ai/7", HEAD, issue=7)
            ops.begin(dict(command="pr", sha=HEAD))
            ops.confirm(pr=3)
            ops.begin(dict(command="merge", parent=HEAD, sha=HEAD, pr=3, base_sha=BASE))
        self.replace(rc.flow, "clean_main").return_value = TIP
        self.replace(rc.flow, "completed").return_value = 3
        self.replace(rc.gh_pr, "graphql_pull").return_value = {"mergeCommit": {"oid": TIP}}
        self.replace(rc, "runs").return_value = self.api.runs
        ci_green = {"value": True}

        def ci(api, root, tip, branch):
            self.assertIs(api, self.api)
            return ci_green["value"]

        ci = self.replace(release, "ci", Mock(side_effect=ci))
        original = self.api.get
        commit = {"tree": {"sha": TREE}}

        def get(path):
            if path.endswith("/issues/7"):
                return dict(ISSUE, state="closed")
            if path.endswith("/branches/main"):
                return dict(protected=True, commit=dict(sha=TIP))
            if path.endswith("/git/commits/" + TIP):
                return commit
            return original(path)

        self.api.get = get
        self.replace(workspace, "REPO_ID", 11)
        self.replace(workspace, "binding").return_value = ({}, {})
        oc = self.replace(workspace, "oc")

        def tick():
            return workspace.tick(self.api, {"enabled": True}, TIP)

        writes = self.api.writes.copy()
        with self.store.locked():
            self.assertRaises(rc.Failure, tick)
        for obj, change in ((commit["tree"], dict(sha=BASE)), (self.api.pr["head"], dict(sha=BASE)),
                            (self.api.pr["base"], dict(sha=TIP)), (self.api.reviews[0], dict(state="DISMISSED")),
                            (self.api.runs[0], dict(conclusion="failure"))):
            with patch.dict(obj, change):
                self.assertRaises(rc.Failure, tick)
                self.assertEqual(workspace.pending(), ATTEMPT)
        ci_green["value"] = False
        self.assertRaises(rc.Failure, tick)
        self.assertEqual(workspace.pending(), ATTEMPT)
        ci_green["value"] = True
        self.assertEqual(tick(), "completed")
        self.assertIsNone(workspace.pending())
        self.assertEqual(writes, self.api.writes)
        self.assertIs(ci.call_args.args[0], self.api)
        oc.assert_not_called()

    def test_completed_merge_after_main_advanced_by_manual_pr(self):
        later = "e" * 40
        effect = dict(command="merge", parent=HEAD, sha=HEAD, pr=3, base_sha=BASE)
        with self.operations() as ops:
            rc.gh_pr.run(self.api, "review", DATA)
            rc.gh_history.record(self.api, "ai/7", HEAD)
            rc.gh_history.record(self.api, "ai/7", HEAD, issue=7)
            ops.begin(dict(command="pr", sha=HEAD))
            ops.confirm(pr=3)
            ops.begin(effect)
            ops.confirm(pr=3, sha=HEAD, merge_commit_sha=TIP)
        update = rc.Store("github-main-update")
        with update.locked() as lock:
            rc.flow.save(update, lock, None, rc.merge_owner(ATTEMPT, effect))
        self.api.pr.update(state="closed", merged=True, merged_by=self.api.bots["develop"])
        self.replace(rc.flow, "clean_main").return_value = later
        self.replace(rc.gh_pr, "graphql_pull").return_value = {
            "merged": True, "mergeCommit": {"oid": TIP}, "headRefOid": HEAD}
        self.replace(rc, "runs").return_value = self.api.runs
        self.replace(rc.flow, "git", Mock(return_value=Mock(returncode=0)))
        ci = self.replace(release, "ci", Mock(return_value=True))
        original_get, original_pages = self.api.get, self.api.pages

        def get(path):
            if path.endswith("/issues/7"):
                return dict(ISSUE, state="closed", state_reason="completed")
            if path.endswith("/branches/main"):
                return dict(name="main", protected=True, commit=dict(sha=later))
            if path.endswith("/git/commits/" + TIP):
                return {"tree": {"sha": TREE}}
            return original_get(path)

        def pages(path):
            if path.endswith(f"/commits/{TIP}/pulls"):
                return [self.api.pr]
            return original_pages(path)

        self.api.get, self.api.pages = get, pages
        self.replace(workspace, "REPO_ID", 11)
        self.replace(workspace, "binding").return_value = ({}, {})
        self.replace(workspace, "oc")
        with self.operations() as ops:
            ops.save(sending="pending-delivery")
        self.assertRaises(rc.Failure, workspace.tick, self.api, {"enabled": True}, later)
        self.assertEqual(workspace.pending(), ATTEMPT)
        self.assertEqual(update.snapshot()[0], rc.merge_owner(ATTEMPT, effect))
        with self.operations() as ops:
            ops.save(sending=None)
        with rc.directory(self.target):
            before = rc.Store("github-operations").snapshot()[0]
        self.assertEqual(workspace.tick(self.api, {"enabled": True}, later), "completed")
        self.assertIsNone(workspace.pending())
        self.assertEqual(update.snapshot()[0], {"idle": True})
        with rc.directory(self.target):
            self.assertEqual(rc.Store("github-operations").snapshot()[0], before)
        rc.flow.git.assert_called_with("merge-base", "--is-ancestor", TIP, later)
        self.assertIs(ci.call_args.args[0], self.api)
        self.assertEqual(ci.call_args.args[2], later)
