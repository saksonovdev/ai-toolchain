import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
with patch.object(sys, "path", [str(HERE.parent / "scripts"), str(HERE), *sys.path]):
    import agent_workflows as gh
    import local_config
    from local_config import Failure
    from test_gh_issues import BOT, Fixture, ISSUE, OTHER, PR, RESUMER, ROOT


RUN = {"command": "implement-issue", "repo_id": 10}
CHECK = {"command": "verify-checkouts", "repo_id": 10}
STATUS = {"command": "attempt-status", "repo_id": 10}
SELECT = {"command": "select-issue", "repo_id": 10}
BASE = "a" * 40
TIP = "b" * 40
MAIN = ROOT + "/branches/main"
HEAD = "c" * 40


class DispatchAPI(Fixture):
    merge_tip = TIP

    def send(self, method, path, payload, expected=200):
        if path == "/graphql" and payload["query"] == gh.gh_pr.MERGED:
            assert method == "POST"
            assert payload["variables"] == {"owner": "example", "name": "work", "number": 8}
            result = {"merged": True, "headRefOid": HEAD, "mergeCommit": {"oid": self.merge_tip}}
            return {"data": {"repository": {"pullRequest": result}}}
        return super().send(method, path, payload, expected)


class DispatchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(tmp.name)
        self.mock(local_config, "require_checkout")
        self.git = self.mock(gh, "git")
        self.local = {"symbolic-ref": b"refs/heads/main\n", "rev-parse": (BASE + "\n").encode(),
                      "status": b""}
        self.git.side_effect = lambda cmd, *_: SimpleNamespace(returncode=0, stdout=self.local[cmd])
        self.worker = self.mock(subprocess, "run")
        self.worker.return_value.returncode = 0
        self.reset_queue()

    def reset_queue(self):
        self.local["status"] = b""
        self.local["rev-parse"] = (BASE + "\n").encode()
        self.api = DispatchAPI()
        self.api.issue["title"] = "untrusted --auto"
        self.api.rocket(1)
        self.api.resources[MAIN] = {"name": "main", "protected": True, "commit": {"sha": BASE}}
        self.addCleanup(self.assertEqual, self.api.writes, [])

    def mock(self, obj, name):
        p = patch.object(obj, name)
        self.addCleanup(p.stop)
        return p.start()

    def invoke(self, data):
        if not isinstance(data, dict):
            return gh.run(self.api, "select-issue", data)
        args = dict(data)
        return gh.run(self.api, args.pop("command", "select-issue"), args)

    def merge(self):
        self.api.issue.update(state="closed", state_reason="completed")
        self.api.resources[MAIN]["commit"]["sha"] = TIP
        self.local["rev-parse"] = (TIP + "\n").encode()
        self.api.resources[f"{ROOT}/commits/{TIP}/pulls"] = [{"number": 8}]
        repo = {"id": 10, "full_name": self.api.repo}
        self.api.resources[PR].update(
            state="closed", merged=True, merged_by=BOT,
            head={"repo": repo, "ref": "ai/7", "sha": HEAD}, base={"repo": repo, "ref": "main"},
        )

    def test_strict_input(self):
        ack = {"command": "acknowledge-attempt", "repo_id": 10, "attempt": "a" * 32, "confirmed": True}
        for data in (None, [], {"mode": []}, {"mode": "other"}, {"mode": "run"},
                     {"mode": "check-main"}, {**CHECK, "path": "/tmp"}, {**CHECK, "repo_id": 11},
                     {"workflows": False}, {"mode": "preview", "repo_id": 11},
                     {**STATUS, "repo_id": 11}, {**RUN, "repo_id": True},
                     {**RUN, "repo_id": 11}, {**RUN, "issue": 7}, {**ack, "confirmed": 1},
                     {**ack, "attempt": "../"}, {**ack, "workflows": True}):
            with self.subTest(data=data), self.assertRaises(Failure):
                self.invoke(data)
        self.worker.assert_not_called()
        self.assertFalse(Path(".local").exists())

    def test_check_main_without_queue_or_journal(self):
        record = b"worktree /repo main\0HEAD " + BASE.encode() + b"\0branch refs/heads/main\0\0"
        trusted = str(Path(gh.__file__).resolve().parents[2])
        roots = ("/repo main", trusted)
        values = {("worktree",): record, ("rev-parse",): b"/common\n",
                  (roots[0], "--git-common-dir"): b"/common\n"}
        for root in roots:
            for key, value in {
                "HEAD": b"refs/heads/main\n", "--verify": (BASE + "\n").encode(),
                "refs/remotes/origin/main": (BASE + "\n").encode(),
                "--show-prefix": b"\n",
                "--ignore-submodules=none": b"",
            }.items():
                values[root, key] = value

        def result(*args):
            key = (args[1], "--verify" if args[-2:] == ("--verify", "HEAD") else args[-1])
            return SimpleNamespace(returncode=0, stdout=values[key if args[0] == "-C" else args[:1]])

        self.git.side_effect = result
        store = self.mock(gh, "Store")
        queue = self.mock(gh, "select")
        same = self.mock(Path, "samefile")
        same.return_value = True
        with self.assertRaisesRegex(Failure, "отдельную доверенную"):
            self.invoke(CHECK)
        same.assert_called_once_with(Path(trusted))
        same.return_value = False
        self.assertEqual(self.invoke(CHECK), {"status": "clean", "repo_id": 10, "sha": BASE})
        for key in values:
            with self.subTest(key=key), patch.dict(values, {key: b"unexpected"}), self.assertRaises(Failure):
                self.invoke(CHECK)
        for listing in (record * 2, record.replace(b"heads/main", b"heads/ai/7")):
            with patch.dict(values, {("worktree",): listing}), self.assertRaises(Failure):
                self.invoke(CHECK)
        with patch.dict(self.api.resources[MAIN], protected=False), self.assertRaises(Failure):
            self.invoke(CHECK)
        store.assert_not_called()
        queue.assert_not_called()
        self.worker.assert_not_called()

    def test_preview_on_dirty_checkout(self):
        self.local["status"] = b" M file"
        result = self.invoke(SELECT)
        self.assertEqual(set(result), {"status", "repo_id", "issue", "snapshot"})
        self.assertEqual((result["status"], result["issue"]), ("preview", 7))
        self.assertRegex(result["snapshot"], "^[a-f0-9]{64}$")
        self.git.assert_not_called()
        self.worker.assert_not_called()
        self.assertEqual(self.invoke(STATUS), {"repo_id": 10, "status": "idle"})

    def test_empty_stale_paused_and_linked(self):
        queue = self.api.resources[ROOT + "/issues?state=open"]
        queue.clear()
        empty = {"repo_id": 10, "status": "empty"}
        self.assertEqual(self.invoke(RUN), empty)
        queue.append(self.api.issue)
        self.api.label("agent:paused", 2)
        self.assertEqual(self.invoke(RUN), empty)
        self.api.label("agent:paused", 3, remove=True)
        self.assertEqual(self.invoke(RUN), empty)
        self.api.label("agent:ready", 4)
        self.api.links.update(totalCount=1, nodes=[
            {"number": 8, "state": "OPEN", "repository": {"databaseId": 10}},
        ])
        self.assertEqual(self.invoke(RUN), empty)
        self.worker.assert_not_called()

    def test_queue_requires_both_delegated_signals_after_manual_unpause(self):
        self.api.approvers = [{"github_id": "2", "permissions": ["approve-development"]},
                              {"github_id": "4", "permissions": ["resume-development"]}]
        self.api.label("agent:paused", 2)
        self.api.label("agent:paused", 3, remove=True)
        self.api.rocket(4, OTHER)
        self.assertEqual(self.invoke(RUN)["status"], "empty")
        self.api.rocket(5, RESUMER)
        self.assertEqual(self.invoke(SELECT)["issue"], 7)
        self.api.approvers.pop(0)
        self.assertEqual(self.invoke(RUN)["status"], "empty")
        self.worker.assert_not_called()

    def test_classification_labels_do_not_change_admission_route_or_pending(self):
        base = [{"name": "bug"}, {"name": "area:github"}, {"name": "priority:P0"},
                {"name": "status:blocked"}, {"name": "foreign-label"}]
        self.assertTrue(gh.may_have_approval({"labels": [*base, {"name": "agent:ready"}],
                                              "reactions": {"rocket": 0}}))
        self.assertEqual(gh.route({"labels": base}), gh.PRIMARY)
        self.assertEqual(gh.route({"labels": [*base, {"name": "agent:maintenance"}]}),
                         gh.MAINTENANCE)
        self.assertFalse(gh.may_have_approval({"labels": [
            *base, {"name": "agent:ready"}, {"name": "agent:paused"}], "reactions": {"rocket": 1}}))
        pending = dict(status="pending", issue=7)
        with patch.object(gh, "dispatch"), patch.object(gh, "read_state",
                                                       return_value=(pending, None)), \
                patch.object(gh.gh_issues, "run") as run:
            self.assertEqual(gh.handle(self.api, "select-issue", {}), pending)
            run.assert_not_called()

    def test_lock_before_selection_and_first_eligible_only(self):
        seen = []

        def inspect(api, command, data):
            if command == "queue":
                with self.assertRaises(Failure):
                    self.invoke(SELECT)
                return [{"number": i, "labels": []} for i in (9, 7, 3)]
            n = data["issue"]
            seen.append(n)
            return {"repo_id": 10, "issue": {"number": n, "id": 70, "labels": []}, "snapshot": "e" * 64,
                    "admission": {"paused": n == 3, "fresh": ["rocket"]}, "linked": []}

        with patch.object(gh.gh_issues, "run", side_effect=inspect):
            self.assertEqual(self.invoke(SELECT)["issue"], 7)
        self.assertEqual(seen, [3, 7])

    def test_independent_dispatch_and_route_change(self):
        issues = {n: dict(number=n, id=100 + n, labels=[]) for n in (7, 8)}
        label = {"name": "agent:maintenance"}
        issues[8]["labels"].append(label)
        status = dict(fresh=["rocket"], paused=False, pause_at=None)
        launches = []

        def inspect(api, command, data):
            if command == "queue":
                return list(issues.values())
            return dict(repo_id=10, issue=issues[data["issue"]], admission=status,
                        linked=[], snapshot="e" * 64)

        def run(lane):
            return gh.handle(self.api, "implement-issue", {}, lane=lane, launch=launch)

        def launch(active):
            launches.append(active)
            if active["issue"] == 7:
                # Основная выдача всё ещё удерживает свою блокировку.
                issues[7]["labels"].append(label)
                self.assertRaises(Failure, run, gh.MAINTENANCE)
            raise TimeoutError

        with patch.object(gh.gh_issues, "run", side_effect=inspect):
            for change in (dict(fresh=[]), dict(paused=True), dict(pause_at="now", fresh_resume=[])):
                with patch.dict(status, change):
                    self.assertEqual(run(gh.MAINTENANCE)["status"], "empty")
            self.assertRaises(Failure, run, gh.PRIMARY)
            self.assertEqual([a["issue"] for a in launches], [7, 8])
            for lane, row in zip((gh.PRIMARY, gh.MAINTENANCE), launches):
                self.assertRaises(Failure, run, lane)
                self.assertEqual(gh.current_attempt(10, row["issue"]), row)
            self.assertEqual(len(launches), 2)

    def test_no_launch_on_uncertain_queue_or_unsafe_base(self):
        for key in self.local:
            with patch.dict(self.local, {key: b"unexpected"}), self.assertRaises(Failure):
                self.invoke(RUN)
        with patch.dict(self.api.resources[MAIN], protected=False), self.assertRaises(Failure):
            self.invoke(RUN)
        self.api.issue["comments"] = 1
        with self.assertRaises(Failure):
            self.invoke(RUN)
        self.worker.assert_not_called()
        self.assertEqual(self.invoke(STATUS)["status"], "idle")

    def test_missing_or_untrusted_rules_before_reservation(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder).resolve() / "autodev.md"
            original = gh.AUTODEV_RULES
            with patch.object(gh, "AUTODEV_RULES", path):
                self.assertRaises(Failure, self.invoke, RUN)
                path.write_text("# Регламент AutoDev\n")
                self.assertRaises(Failure, self.invoke, RUN)
                path.unlink()
                path.symlink_to(original)
                self.assertRaises(Failure, self.invoke, RUN)
        self.worker.assert_not_called()
        self.assertEqual(self.invoke(STATUS)["status"], "idle")

    def test_optional_workspace_rules_are_required_when_linked(self):
        with tempfile.TemporaryDirectory() as folder:
            parent = Path(folder).resolve()
            path = parent / "repo/docs/agents/autodev.md"
            path.parent.mkdir(parents=True)
            path.write_bytes(gh.AUTODEV_RULES.read_bytes())
            with patch.object(gh, "AUTODEV_RULES", path):
                self.assertIn(str(path), gh.autodev_prompt())
                (parent / "AGENTS.md").write_text("[Правила](AUTODEV.md)")
                self.assertRaises(Failure, gh.autodev_prompt)
                local = parent / "AUTODEV.md"
                local.write_text("workspace-only-text")
                prompt = gh.autodev_prompt()
                self.assertIn(str(local), prompt)
                self.assertNotIn("workspace-only-text", prompt)

    def test_success_and_session_contract(self):
        def worker(args, **options):
            state = self.invoke(STATUS)
            self.assertEqual(state["status"], "pending")
            self.assertEqual(args[:4], ["opencode", "run", "--title", f"DevAgent · #7 {state['attempt']}"])
            self.assertEqual(len(args), 5)
            for field in ("issue", "snapshot", "repo_id", "base_sha"):
                self.assertIn(f"{field}={state[field]}", args[-1])
            for required in ("docs/agents/autodev.md", "Личный gh запрещён", "вне AutoDev",
                             "только как резерв", "невозможно выполнить от имени бота",
                             "Фоновые и таймерные сессии резерв не используют",
                             "### Условия слияния",
                             "source=queue", "AGENTS.md", "независимое ревью", "указания",
                             "approve-development", "resume-development", "Не меняй approvers",
                             "После слияния обязательно", "только чтения", "все изменения",
                             "с последнего релиза", "очередь", "открытые PR", "SemVer",
                             "выпускать или подождать", "Не создавай теги", "не публикуй",
                             "разрешена только\nagent:checkout:verify из доверенной копии",
                             "Не вызывай agent:issue:implement\nили agent:attempt:acknowledge",
                             "ответе этой сессии"):
                self.assertIn(required, args[-1])
            self.assertNotIn("untrusted", str(args))
            self.assertNotIn("GH_TOKEN", options["env"])
            self.assertEqual(options["env"]["https_proxy"], "http://localhost:9999")
            self.assertTrue(options["start_new_session"])
            for stream in ("stdin", "stdout", "stderr"):
                self.assertEqual(options[stream], subprocess.DEVNULL)
            with self.assertRaises(Failure):
                self.invoke({**RUN, "command": "acknowledge-attempt", "attempt": state["attempt"], "confirmed": True})
            self.merge()
            return SimpleNamespace(returncode=0)

        self.worker.side_effect = worker
        with patch.dict(os.environ, GH_TOKEN="untrusted", https_proxy="http://localhost:9999"):
            result = self.invoke(RUN)
        self.worker.assert_called_once()
        self.assertEqual((result["status"], result["pr"]), ("completed", 8))
        self.assertEqual(self.invoke(STATUS)["status"], "idle")

    def test_interruption_blocks_until_exact_local_ack(self):
        self.worker.side_effect = KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.invoke(RUN)
        self.mock(self.api, "get")
        self.mock(self.api, "pages")
        state = self.invoke(STATUS)
        self.assertEqual(self.invoke(SELECT), state)
        self.assertRegex(state["attempt"], "^[0-9a-f]{32}$")
        ack = {**RUN, "command": "acknowledge-attempt", "confirmed": True, "attempt": state["attempt"]}
        for data in (RUN, {**ack, "attempt": "0" * 32}, {**ack, "repo_id": 11}):
            with self.assertRaises(Failure):
                self.invoke(data)
        self.assertEqual(self.invoke(ack)["status"], "acknowledged")
        with self.assertRaises(Failure):
            self.invoke(ack)
        self.assertEqual(self.invoke(STATUS)["status"], "idle")
        self.worker.assert_called_once()
        self.api.get.assert_not_called()
        self.api.pages.assert_not_called()

    def test_journal_failure_prevents_launch(self):
        with patch.object(gh.os, "fsync", side_effect=OSError), self.assertRaises(Failure):
            self.invoke(RUN)
        self.worker.assert_not_called()

    def test_successful_exit_without_merge_stays_pending(self):
        with self.assertRaises(Failure):
            self.invoke(RUN)
        self.worker.assert_called_once()
        self.assertEqual(self.invoke(STATUS)["status"], "pending")

    def test_unconfirmed_results_never_clear_attempt(self):
        def worker(*args, **kwargs):
            self.merge()
            if case == "expired":
                self.mock(self.api, "get").side_effect = Failure("expired credential")
            elif case == "dirty":
                self.local["status"] = b"?? file"
            elif case == "wrong issue":
                self.api.resources[ISSUE]["id"] = 71
            elif case == "not completed":
                self.api.issue["state_reason"] = "not_planned"
            elif case == "wrong branch":
                self.api.resources[PR]["head"]["ref"] = "ai/77"
            elif case == "foreign":
                self.api.resources[PR]["user"] = {"id": 57, "login": "other"}
            elif case == "not merged":
                self.api.resources[PR]["merged"] = False
            elif case == "wrong merge":
                self.api.merge_tip = BASE
            elif case == "wrong head":
                self.api.resources[PR]["head"]["sha"] = BASE
            elif case == "missing binary":
                raise OSError("private path")
            return SimpleNamespace(returncode=int(case == "failed"))

        self.worker.side_effect = worker
        for case in ("failed", "dirty", "wrong issue", "not completed", "wrong branch",
                     "foreign", "not merged", "wrong merge", "wrong head", "missing binary", "expired"):
            with self.subTest(case=case):
                self.reset_queue()
                with self.assertRaises(Failure) as raised:
                    self.invoke(RUN)
                self.assertEqual(str(raised.exception), gh.PENDING)
                state = self.invoke(STATUS)
                self.assertEqual(state["status"], "pending")
                self.invoke({**RUN, "command": "acknowledge-attempt", "confirmed": True, "attempt": state["attempt"]})


if __name__ == "__main__":
    unittest.main()
