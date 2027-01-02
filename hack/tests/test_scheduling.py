"""Гибридное расписание Scheduler: события, резервный таймер и сроки."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import scheduling as sc
import workspace as ws


NOW = 1_800_000_000


def git(root, *args):
    return subprocess.check_output(
        ["/usr/bin/git", *args], cwd=root, text=True,
        env={"PATH": "/usr/bin:/bin", "HOME": str(root), "GIT_CONFIG_NOSYSTEM": "1",
             "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_AUTHOR_NAME": "T", "GIT_COMMITTER_NAME": "T",
             "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_EMAIL": "t@example.com"})


def make_checkout(root):
    git(root, "init", "-q", "-b", "main")
    (Path(root) / ".gitignore").write_text("/.local/\n", encoding="utf-8")
    git(root, "add", ".gitignore")
    git(root, "commit", "-qm", "base")


def write_manifest(root, service, data):
    base = Path(root) / ".local" / "config" / service
    base.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = base / "manifest.json"
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    path.chmod(0o600)


class SchedulingTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        make_checkout(self.root)
        self.calls = []
        p = patch.object(sc, "run_automation", side_effect=self.kernel)
        p.start()
        self.addCleanup(p.stop)

    def kernel(self, timer_id):
        self.calls.append(timer_id)

    def enable(self, timer="aut_timer"):
        write_manifest(self.root, "workspace", {
            "root": str(self.root), "repo_id": sc.REPO_ID, "enabled": True, "timer": timer,
        })

    def test_plan_intervals(self):
        base = NOW
        self.assertEqual(sc.plan(base, result="empty")["due"], None)
        plan = sc.plan(base, result="waiting-ci",
                       observed={"ci": {"status": "in-progress"}})
        self.assertEqual((plan["due"], plan["reason"], plan["provider_failures"]),
                         (base + 120, "ci-poll", 0))
        plan = sc.plan(base, result="waiting", waiting_until=base + 350)
        self.assertEqual((plan["due"], plan["reason"]), (base + 350, "waiting-until"))
        for failures, delay in enumerate((120, 240, 480, 900, 900), 1):
            plan = sc.plan(base, result="waiting-worker",
                           observed={"provider": {"status": "unavailable"}},
                           provider_failures=failures - 1)
            self.assertEqual((plan["due"], plan["reason"], plan["provider_failures"]),
                             (base + delay, "provider-backoff", failures))
        recovered = sc.plan(base, result="waiting-worker",
                            observed={"provider": {"status": "unknown"}},
                            provider_failures=4)
        self.assertEqual((recovered["due"], recovered["provider_failures"]), (None, 0))

    def test_early_tick_and_reset_deadline(self):
        self.enable()
        start = sc.begin_tick(NOW, root=self.root)
        finished = sc.finish_tick(
            start, {"due": NOW + 360, "reason": "waiting-until", "provider_failures": 0},
            now=NOW, fallback_next=NOW + 900, root=self.root)
        self.assertEqual(finished["next_check"],
                         {"at": NOW + 360, "reason": "waiting-until", "source": "wake"})
        # Ранний резервный такт перед подтверждённым сроком не откладывает
        # сверку ещё на 15 минут: назначается пробуждение на допустимый срок.
        finished = sc.finish_tick(
            start, {"due": NOW + 360, "reason": "waiting-until", "provider_failures": 0},
            now=NOW, fallback_next=NOW + 300, root=self.root)
        self.assertEqual(finished["next_check"],
                         {"at": NOW + 360, "reason": "waiting-until", "source": "wake"})
        # Совпадение с резервным тактом не создаёт второй запуск.
        finished = sc.finish_tick(
            start, {"due": NOW + 300, "reason": "waiting-until", "provider_failures": 0},
            now=NOW, fallback_next=NOW + 300, root=self.root)
        self.assertEqual(finished["next_check"],
                         {"at": NOW + 300, "reason": "waiting-until", "source": "fallback"})

    def test_event_wakes_existing_timer_and_coalesces(self):
        self.enable("aut_primary")
        seq = sc.emit("review-published", issue=7, pr=12, sha="a" * 40,
                      source="cli", now=NOW, root=self.root)
        self.assertEqual(seq, 1)
        self.assertEqual(self.calls, ["aut_primary"])
        sc.emit("merge-confirmed", issue=7, pr=12, sha="b" * 40,
                source="cli", now=NOW + 1, root=self.root)
        self.assertEqual(self.calls, ["aut_primary"])
        state = sc.load_state(self.root)
        self.assertEqual(len(state["events"]), 1)
        self.assertEqual(state["events"][0]["kinds"], ["merge-confirmed", "review-published"])
        self.assertEqual((state["events"][0]["seq"], state["run_requested"]), (2, 1))
        start = sc.begin_tick(NOW + 2, root=self.root)
        self.assertEqual((start["reason"], start["detail"]), ("event", "merge-confirmed,review-published"))
        finished = sc.finish_tick(start, {"provider_failures": 0}, now=NOW + 2,
                                  fallback_next=NOW + 900, root=self.root)
        self.assertEqual(finished["events_remaining"], [])
        self.assertEqual(finished["next_check"]["at"], NOW + 900)
        self.assertEqual(sc.load_state(self.root)["processed"], 2)
        sc.emit("push", issue=8, source="cli", now=NOW + 3, root=self.root)
        self.assertEqual(self.calls, ["aut_primary", "aut_primary"])

    def test_event_during_tick_keeps_followup(self):
        self.enable("aut_primary")
        start = sc.begin_tick(NOW, root=self.root)
        with patch.object(sc, "busy", return_value=True):
            sc.emit("review-published", issue=7, source="cli", now=NOW + 1, root=self.root)
        self.assertEqual(self.calls, [])
        finished = sc.finish_tick(start, {"provider_failures": 0}, now=NOW + 1,
                                  fallback_next=NOW + 900, root=self.root)
        self.assertEqual(len(finished["events_remaining"]), 1)
        self.assertEqual(finished["next_check"],
                         {"at": NOW + 2, "reason": "event-followup", "source": "wake"})
        self.assertEqual(sc.load_state(self.root)["processed"], 0)
        # Событие уже учтено в сроке; повторный kick не создаёт второй запуск.
        self.assertFalse(sc.kick(self.root))
        self.assertEqual(self.calls, [])

    def test_busy_event_is_kept_and_kicked_once(self):
        self.enable("aut_primary")
        with patch.object(sc, "busy", return_value=True):
            sc.emit("review-published", issue=7, source="cli", now=NOW, root=self.root)
        self.assertEqual(self.calls, [])
        self.assertEqual(len(sc.load_state(self.root)["events"]), 1)
        with patch.object(sc, "busy", return_value=False):
            self.assertTrue(sc.kick(self.root))
            self.assertFalse(sc.kick(self.root))
        self.assertEqual(self.calls, ["aut_primary"])

    def test_late_duplicate_and_reordered_events(self):
        self.enable()
        sc.emit("review-published", issue=7, source="cli", now=NOW + 20, root=self.root)
        sc.emit("review-published", issue=7, source="cli", now=NOW + 10, root=self.root)
        sc.emit("review-published", issue=9, source="cli", now=NOW + 5, root=self.root)
        state = sc.load_state(self.root)
        self.assertEqual(len(state["events"]), 2)
        self.assertEqual(sorted(e["key"] for e in state["events"]), ["issue:7", "issue:9"])
        issue7 = next(e for e in state["events"] if e["key"] == "issue:7")
        self.assertEqual((issue7["at"], issue7["kinds"], issue7["seq"]),
                         (NOW + 10, ["review-published"], 2))

    def test_restart_keeps_provider_backoff_and_pending(self):
        self.enable()
        start = sc.begin_tick(NOW, root=self.root)
        sc.finish_tick(start, {"due": NOW + 240, "reason": "provider-backoff",
                               "provider_failures": 2},
                      now=NOW, fallback_next=NOW + 900, root=self.root)
        with patch.object(sc, "busy", return_value=True):
            sc.emit("review-published", issue=7, source="cli", now=NOW + 1, root=self.root)
        state = sc.load_state(self.root)
        self.assertEqual(state["provider_failures"], 2)
        self.assertEqual(state["next_check"]["at"], NOW + 240)
        self.assertEqual(len(state["events"]), 1)
        start = sc.begin_tick(NOW + 2, root=self.root)
        finished = sc.finish_tick(start, {"provider_failures": 0}, now=NOW + 2,
                                  fallback_next=NOW + 900, root=self.root)
        self.assertEqual(finished["provider_failures"], 0)

    def test_signal_command_has_no_permission_semantics(self):
        kind, fields = sc.signal_command("review", {"issue": 7, "pr": 12, "sha": "c" * 40})
        self.assertEqual(kind, "review-published")
        self.assertEqual(fields, {"issue": 7, "pr": 12, "sha": "c" * 40, "source": "cli"})
        self.assertIsNone(sc.signal_command("commit", {"issue": 7}))
        kind, fields = sc.signal_command("merge", {"issue": 7, "pr": 12, "sha": "bad"})
        self.assertEqual(fields, {"issue": 7, "pr": 12, "sha": None, "source": "cli"})

    def test_invalid_event_rejected(self):
        self.enable()
        for kwargs in (dict(kind="Bad Event"), dict(kind="push", issue=0),
                       dict(kind="push", sha="abc"), dict(kind="push", source="a b")):
            with self.subTest(kwargs=kwargs), self.assertRaises(sc.Failure):
                sc.emit(root=self.root, **kwargs)


class WakeTimerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        make_checkout(self.root)
        self.entries = []
        self.counter = 0
        self.calls = []
        self.roles = {}
        for p in (patch.object(ws, "ROOT", self.root), patch.object(ws, "oc", side_effect=self.oc)):
            p.start()
            self.addCleanup(p.stop)
        self.state = {"Scheduler": "ses_sched", "SpecAgent": "ses_spec", "enabled": True,
                      "root": str(self.root), "repo_id": sc.REPO_ID, "status": "active",
                      "timer": "aut_1"}
        self.entries.append({
            "id": "aut_1", "name": ws.NAME, "sessionID": "ses_sched",
            "directory": str(self.root), "trigger": dict(ws.TRIGGER),
            "action": ws.action(), "status": "active", "nextDueAt": (NOW + 900) * 1000,
        })

    def oc(self, method, path, body=None):
        self.calls.append((method, path, body))
        if method == "post" and path == ws.AUTOMATION:
            self.counter += 1
            item = dict(body, id=f"aut_{self.counter + 100}", status="active",
                        runCount=0, time={"created": 1, "updated": 1})
            self.entries.append(item)
            return item
        if path.startswith(ws.AUTOMATION + "/"):
            rest = path[len(ws.AUTOMATION + "/"):]
            ident, _, action = rest.partition("/")
            item = next(e for e in self.entries if e["id"] == ident)
            if method == "patch":
                item.update(body)
            elif action == "pause":
                item["status"] = "paused"
            elif action == "resume":
                item["status"] = "active"
            return item
        if path == ws.AUTOMATION and method == "get":
            return self.entries
        raise AssertionError((method, path))

    def test_single_wake_timer_lifecycle(self):
        next_check = {"at": NOW + 120, "reason": "ci-poll", "source": "wake"}
        self.assertTrue(ws.sync_wake(self.state, next_check))
        wake = self.state["wake"]
        self.assertEqual(wake["id"], "aut_101")
        self.assertEqual(wake["due"], NOW + 120)
        self.assertEqual(wake["trigger"], {"type": "at", "at": ws.iso_time(NOW + 120)})
        self.assertEqual(len([e for e in self.entries if e["name"] == ws.WAKE_NAME]), 1)
        # Повторный такт с тем же сроком не создаёт второй таймер и не пишет в OpenCode.
        calls_before = len(self.calls)
        self.assertFalse(ws.sync_wake(self.state, next_check))
        self.assertEqual(len(self.calls), calls_before)
        # Новый срок переносится тем же идентификатором.
        self.assertTrue(ws.sync_wake(self.state, {"at": NOW + 60, "reason": "waiting-until",
                                                  "source": "wake"}))
        self.assertEqual(self.state["wake"]["id"], "aut_101")
        self.assertEqual(self.state["wake"]["due"], NOW + 60)
        self.assertEqual(len([e for e in self.entries if e["name"] == ws.WAKE_NAME]), 1)
        # Резервный такт раньше срока ставит пробуждение на паузу.
        self.assertFalse(ws.sync_wake(self.state, {"at": NOW + 900, "reason": "fallback",
                                                   "source": "fallback"}))
        item = next(e for e in self.entries if e["name"] == ws.WAKE_NAME)
        self.assertEqual(item["status"], "paused")
        self.assertEqual(self.state["wake"]["status"], "paused")
        # После восстановления срока используется тот же таймер.
        self.assertTrue(ws.sync_wake(self.state, {"at": NOW + 150, "reason": "ci-poll",
                                                  "source": "wake"}))
        item = next(e for e in self.entries if e["name"] == ws.WAKE_NAME)
        self.assertEqual((item["status"], item["trigger"]["at"]),
                         ("active", ws.iso_time(NOW + 150)))
        self.assertEqual(len([e for e in self.entries if e["name"] == ws.WAKE_NAME]), 1)

    def test_timer_validation_rejects_orphan_and_tamper(self):
        item = ws.timer(self.state)
        self.assertEqual(item["id"], "aut_1")
        ws.sync_wake(self.state, {"at": NOW + 120, "reason": "ci-poll", "source": "wake"})
        self.assertEqual(ws.timer(self.state)["id"], "aut_1")
        wake = next(e for e in self.entries if e["name"] == ws.WAKE_NAME)
        original = wake["action"]
        wake["action"] = dict(original, command=original["command"] + " ")
        self.assertRaises(ws.Failure, ws.timer, self.state)
        wake["action"] = original
        self.state.pop("wake")
        self.assertRaises(ws.Failure, ws.timer, self.state)


    def test_apply_schedule_creates_single_wake_and_diagnostics(self):
        previous = Path.cwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, previous)
        start = sc.begin_tick(NOW, root=Path.cwd())
        plan_data = sc.plan(NOW, result="waiting-ci",
                            observed={"ci": {"status": "in-progress"}})
        finished, schedule = ws.apply_schedule(
            self.state, self.entries[0], "primary", start, plan_data, NOW)
        self.assertEqual(finished["next_check"],
                         {"at": NOW + 120, "reason": "ci-poll", "source": "wake"})
        self.assertEqual(schedule["last_wake"]["reason"], "fallback")
        self.assertEqual(ws.schedule_fields(schedule)["next_check"]["at"], NOW + 120)
        wakes = [e for e in self.entries if e["name"] == ws.WAKE_NAME]
        self.assertEqual(len(wakes), 1)
        self.assertEqual(wakes[0]["trigger"], {"type": "at", "at": ws.iso_time(NOW + 120)})
        # Следующий такт переносит тот же таймер и не дублирует его.
        start = sc.begin_tick(NOW + 1, root=Path.cwd())
        next_plan = sc.plan(NOW + 1, result="waiting-ci",
                            observed={"ci": {"status": "in-progress"}})
        finished, _ = ws.apply_schedule(
            self.state, self.entries[0], "primary", start, next_plan, NOW + 1)
        self.assertEqual(finished["next_check"],
                         {"at": NOW + 121, "reason": "ci-poll", "source": "wake"})
        wakes = [e for e in self.entries if e["name"] == ws.WAKE_NAME]
        self.assertEqual(len(wakes), 1)
        self.assertEqual(wakes[0]["id"], self.state["wake"]["id"])
        self.assertEqual(wakes[0]["trigger"]["at"], ws.iso_time(NOW + 121))
        self.assertEqual(len(self.state["wake"]), 5)

    def test_pause_resume_and_unavailable_wake_keep_fallback(self):
        ws.sync_wake(self.state, {"at": NOW + 120, "reason": "ci-poll", "source": "wake"})
        self.assertTrue(ws.pause_wake(self.state))
        item = next(e for e in self.entries if e["name"] == ws.WAKE_NAME)
        self.assertEqual(item["status"], "paused")
        self.assertIsNone(self.state["wake"]["due"])
        self.assertTrue(ws.resume_wake(self.state))
        self.assertEqual(item["status"], "active")
        state = dict(self.state)
        state.pop("wake")
        state["enabled"] = True
        previous = Path.cwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, previous)
        start = sc.begin_tick(NOW, root=Path.cwd())
        with patch.object(ws, "sync_wake", side_effect=ws.Failure("OpenCode недоступен")):
            _, schedule = ws.apply_schedule(
                state, self.entries[0], "primary", start,
                {"due": NOW + 120, "reason": "ci-poll", "provider_failures": 0}, NOW)
        self.assertTrue(schedule["wake_error"])
        self.assertEqual(schedule["next_check"],
                         {"at": NOW + 120, "reason": "ci-poll", "source": "wake"})

    def test_configure_tick_schedules_wake_and_reports_fields(self):
        write_manifest(self.root, "workspace", {
            "root": str(self.root), "repo_id": sc.REPO_ID, "enabled": True,
            "timer": "aut_1", "Scheduler": "ses_sched", "SpecAgent": "ses_spec",
        })
        previous = Path.cwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, previous)
        observed = {"status": "waiting-ci", "step": "waiting-ci", "sha": "a" * 40,
                    "scheduler": {"status": "busy"}, "worker": {"status": "unknown"},
                    "provider": {"status": "unknown"}, "task": {"status": "unknown"},
                    "pull_request": {"status": "unknown"}, "review": {"status": "unknown"},
                    "ci": {"status": "in-progress"}}
        with patch.object(ws, "checked_timer", return_value=self.entries[0]), \
                patch.object(ws, "pending", return_value=None), \
                patch.object(ws, "tick", return_value="waiting-ci"), \
                patch.object(ws.diagnostics, "observe", return_value=observed), \
                patch.object(ws.time, "time", return_value=NOW):
            result = ws.configure("tick", None, "a" * 40)
        self.assertEqual(result["wake_reason"], "fallback")
        self.assertEqual(result["next_check"],
                         {"at": NOW + 120, "reason": "ci-poll", "source": "wake"})
        saved = ws.Store("workspace").snapshot()[0]
        self.assertEqual(saved["schedule"]["next_check"]["at"], NOW + 120)
        wake = next(e for e in self.entries if e["name"] == ws.WAKE_NAME)
        self.assertEqual(wake["trigger"]["at"], ws.iso_time(NOW + 120))
        self.assertEqual(saved["wake"]["id"], wake["id"])

    def test_worker_completion_emits_signal_for_new_attempt(self):
        attempt = {"issue": 7, "issue_id": 77, "snapshot": "b" * 64,
                   "base_sha": "a" * 40, "attempt": "c" * 32}
        view = {"snapshot": attempt["snapshot"], "issue": {"id": 77, "labels": []}}

        def configure(command, *args):
            return {"enabled": True, "status": "active"}

        def handle(api, command, data, **kwargs):
            kwargs["preflight"](attempt)
            return {"status": "pending"}

        with patch.object(ws, "api", return_value=Mock()), \
                patch.object(ws, "verify", return_value="a" * 40), \
                patch.object(ws, "configure", side_effect=configure), \
                patch.object(ws, "binding", return_value=({}, {})), \
                patch.object(ws, "pending", return_value=None), \
                patch.object(ws.flow, "handle", side_effect=handle), \
                patch.object(ws.flow.gh_issues, "run", return_value=view), \
                patch.object(ws.flow, "route", return_value="primary"), \
                patch.object(ws, "spec_version", return_value="a" * 64), \
                patch.object(ws.spec_agent, "status", return_value="ready"), \
                patch.object(ws.scheduling, "emit_safe") as emit, \
                patch.dict(os.environ, {}, clear=False):
            os.environ.pop("RETRY", None)
            result = ws.online("run", {}, {}, "a" * 40)
        self.assertEqual(result, {"status": "pending"})
        emit.assert_called_once_with("agent-finished", issue=7, source="worker",
                                     root=Path.cwd())

    def test_diagnostics_contain_reason_and_deadline_without_secrets(self):
        state = dict(self.state, schedule={
            "last_wake": {"at": NOW, "reason": "event", "detail": "review-published",
                          "seq": 3, "kinds": ["review-published"]},
            "next_check": {"at": NOW + 120, "reason": "ci-poll", "source": "wake"},
        })
        fields = ws.schedule_fields(state["schedule"])
        self.assertEqual((fields["wake_reason"], fields["wake_detail"]),
                         ("event", "review-published"))
        self.assertEqual(fields["next_check"]["at"], NOW + 120)
        text = json.dumps(fields, ensure_ascii=False)
        self.assertNotIn("token", text)
        self.assertNotIn("KEY", text)


if __name__ == "__main__":
    unittest.main()
