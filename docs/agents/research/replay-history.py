"""Один тест на двух версиях кода из опубликованной истории. Нужны macOS и Git."""

import io
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import Mock, patch


BASE = "540da9db80c7bae8d969f26681dd70b36327dd26"
CANDIDATE = "61b411c11a5fe27c284246949fc46fe2c3a033e1"
RC = "test_reconciliation.Reconciliation."
CASES = (
    ("07f55f7", "test_gh_api.TransportTests.test_large_compare_only_with_bounded_complete_response",
     "local_config.Failure: Запрос GitHub: ошибка соединения или формата ответа GitHub."),
    ("c925591", "test_gh_dispatch.DispatchTests.test_check_main_without_queue_or_journal",
     "AssertionError: Failure not raised"),
    ("fb1df71", "test_agent_workflows.DispatchTests.test_success_and_session_contract",
     r"AssertionError: 'разрешена только\nagent:verify-checkouts из доверенной копии' not found"),
    ("68f8fee", "preview", "AssertionError: Failure not raised"),
    ("c264ddd", "test_gh_cli.WorkflowTests.test_single_role_dispatch_and_permissions",
     "('query', 'gh/example/work/code-review/test-mac/key-01')"),
    ("bd45741", "test_release.ReleaseTests.test_new_work_blocks_publication",
     "AssertionError: Failure not raised by publish"),
    ("35f3eea", "test_recovery.RecoveryTests.test_fast_refusal_only_for_reads",
     "local_config.Failure: Проверьте OpenCode API и состояние операции до повтора."),
    ("e29c23b", RC + "test_review_interruption_before_first_post", "'pending' != 'prepared'"),
    ("e29c23b", RC + "test_push_recovery_before_and_after_history_write", "Ветка уже публиковалась"),
    ("0ce56de", RC + "test_resume_once_per_prepared_review", "'waiting-worker' != 'independent-review'"),
    ("df13ade", RC + "test_choose_ci_on_push_and_pull_request", "Нет однозначного подтверждения операции"),
    ("c735b4c", "advance", "Нет однозначного подтверждения операции"),
    ("30500ae", RC + "test_emergency_conflicting_review_blocks_both_paths", "Failure not raised by emergency"),
    ("30500ae", RC + "test_emergency_same_base_requires_failed_run", "Failure not raised by review_step"),
    ("b3a7964", "test_gh_review.TestReview.test_stale_snapshot_cannot_approve", "Failure not raised by publish"),
    ("b3a7964", RC + "test_old_snapshot_lost_response_and_fix", '"Нет ответа" does not match "Сверьте выдачу'),
    ("e4ffea5", "test_workspace.WorkspaceTest.test_status_then_tick", "Настройка уже выполняется"),
    ("c401ecc", "replace_before_stat", "Нужен обычный файл без дополнительных ссылок"),
    ("540da9d", RC + "test_retire_approval_lost_response", '"Нет ответа" does not match "Сверьте выдачу'),
)


def preview():
    # Старая версия не возвращала planID. Наблюдаем вызов приложения, а не KeyError.
    from test_gh_issue_batch import BatchTest, batch, view

    def check(test):
        test.inspect.return_value = view()
        plan = test.call(confirm=False)
        test.inspect.return_value["snapshot"] = "b" * 64
        data = dict(ids=[1], confirm=True, planID=plan.get("planID"))
        with patch.object(batch, "apply") as app:
            with test.assertRaisesRegex(batch.Failure, "ISSUE_PLAN"):
                batch.run(test.api, "issue-approve", data)
            app.assert_not_called()

    return type("Preview", (BatchTest,), {"runTest": check})()


def replace_before_stat():
    # Способ вызвать гонку не зависит от новой сигнатуры checked().
    from test_workspace import WorkspaceTest, ws

    def check(test):
        test.setup_status()
        manifest = Path(".local/config/workspace/manifest.json")
        previous = manifest.stat()
        fstat = os.fstat
        replacements = []

        def intercept(fd):
            if not replacements and os.path.samestat(previous, fstat(fd)):
                new = manifest.with_suffix(".new")
                shutil.copy(manifest, new)
                new.replace(manifest)
                replacements.append(fd)
            return fstat(fd)

        with patch.object(os, "fstat", intercept):
            test.assertEqual(ws.configure("status", None, "abc")["status"], "active")
        test.assertEqual(len(replacements), 1)

    return type("Replacement", (WorkspaceTest,), {"runTest": check})()


def advance():
    # Без подмены audit_store: в родительской версии нет такого имени.
    from test_reconciliation import Reconciliation, TIP, rc

    def check(test):
        payload = test.emergency_setup(TIP)
        with patch.object(rc.Operations, "confirm", side_effect=rc.Failure("Прерывание")):
            test.assertRaisesRegex(rc.Failure, "Прерывание", test.emergency, payload)
        test.replace(rc, "runs").return_value = test.api.runs
        test.assertEqual(test.review_step(TIP), "confirmed")
        test.assertEqual(test.review_step(TIP), "fix-review")
        test.assertEqual(len(test.api.writes), 1)

    return type("Advance", (Reconciliation,), {"runTest": check})()


def scheduler(test, payload):
    """Настоящие локальные журналы. Вместо хоста — сессия и почтовый ящик."""
    from test_reconciliation import ATTEMPT, HEAD, rc, workspace as ws

    test.replace(ws, "ROOT", test.root)
    test.replace(ws, "TREES", rc.TREES)
    test.replace(ws, "REPO_ID", test.api.repo_id)
    test.replace(ws, "binding").return_value = ({}, None)
    test.replace(ws, "checked_timer").return_value = dict(id="timer", status="active")
    test.replace(rc.gh_issues, "run").return_value = test.view
    test.replace(rc.gh_pr, "graphql_pull").return_value = dict(
        headRefOid=HEAD, baseRefOid=payload["base_sha"],
        reviewThreads=dict(pageInfo={"hasNextPage": False}, nodes=[], totalCount=0))
    test.replace(rc, "runs").return_value = test.api.runs
    get = test.api.get
    test.api.get = lambda path: test.view["issue"] if path.endswith("/issues/7") else get(path)
    store = rc.Store("workspace")
    with store.locked() as lock:
        rc.flow.save(store, lock, None, dict(root=str(test.root), repo_id=test.api.repo_id, enabled=True))
    session = dict(id="ses" + "_fixture", title="queue #7 " + ATTEMPT["attempt"], time={},
                   location=dict(directory=str(test.target)))
    deliveries = []

    def oc(method, path, body=None):
        if method == "get":
            return {} if path.endswith("/active") else [session]
        test.assertEqual((method, path), ("post", "/api/session/" + session["id"] + "/prompt"))
        deliveries.append(body["text"])

    test.replace(ws, "oc", oc)

    def tick():
        return ws.configure("tick", test.api, test.api.main_sha)["status"]

    def accept(step):
        count = len(deliveries)
        test.assertEqual(tick(), step)
        test.assertEqual(len(deliveries), count + 1)
        test.assertIn("Шаг: " + step + ".", deliveries[-1])
        with test.operations() as ops:
            payload["generation"] = ops.state["generation"]
            test.assertIn("generation=" + payload["generation"], deliveries[-1])

    return tick, accept, deliveries


def missing_review(case):
    """Запуск создан, но публикация отзыва не разрешалась либо отклонена."""
    from test_reconciliation import BASE as OLD, TIP, Reconciliation, rc

    def check(test):
        payload = test.review_setup()
        tick, accept, deliveries = scheduler(test, payload)
        accept("independent-review")
        # При отказе второго POST вызывается ещё одна проверка до его отправки.
        rejected = case == "rejected"
        if rejected:
            test.api.reject = "/repos/example/work/pulls/3/reviews"
        rc.read_view.side_effect = [test.view] * (3 if rejected else 2) + [rc.Failure("Стоп до PATCH")]
        with rc.directory(test.target), patch.object(
                rc.flow, "protected_main", side_effect=[OLD, OLD if rejected else TIP]):
            test.assertRaisesRegex(rc.Failure, "Стоп до PATCH", rc.guarded_write,
                                   test.api, "review", payload, rc.gh_pr.run)
        rc.read_view.side_effect = None
        with test.operations(), rc.gh_review.locked(test.api) as journal:
            row = journal.latest(3)
            test.assertEqual((row["status"], row["conclusion"]), ("finishing", "failure"))
            test.assertNotIn("review_id", row)
        if rejected:
            accept("recover-review")
            with rc.directory(test.target):
                result = rc.guarded_write(test.api, "review", payload, rc.gh_pr.run)
            test.assertEqual(result["status"], "failure")
            accept("independent-review")
        else:
            test.api.main_sha = TIP
            test.assertRaisesRegex(rc.Failure, rc.UNKNOWN, tick)
            test.api.pr["base"]["sha"] = test.view["pulls"][0]["base_sha"] = TIP
            test.assertRaisesRegex(rc.Failure, rc.UNKNOWN, tick)
        test.assertFalse(test.api.reviews)
        test.assertEqual(len(test.api.runs), 1)
        test.assertEqual(test.api.runs[0]["conclusion"], "failure" if rejected else None)
        test.assertEqual(len(deliveries), 3 if rejected else 1)
        test.assertEqual([m for m, _ in test.api.writes], ["POST", "POST", "PATCH"] if rejected else ["POST"])

    return type("MissingReview", (Reconciliation,), {"runTest": check})()


def finishing(case):
    """Один и тот же снимок тестов для исходной реализации и кандидата."""
    from test_reconciliation import BASE as OLD, TIP, Reconciliation, rc

    if case in ("no-review", "rejected"):
        return missing_review(case)

    def check(test):
        payload = test.review_setup()
        tick, accept, deliveries = scheduler(test, payload)
        accept("independent-review")
        if case == "budget":
            from gh_api import API, RateLimited

            # Пробуем поставить запрет внутри низкоуровневого call, после before_write.
            original = test.api.send
            test.api.token = "synthetic"
            test.api._client = Mock()
            test.api._client.call.side_effect = RateLimited("Срок ещё не наступил", 1000)

            def gate(method, path, body, expected=200):
                if method == "PATCH":
                    return API._request(test.api, method, path, body, expected)
                return original(method, path, body, expected)

            test.api.send = gate
            with rc.directory(test.target):
                test.assertRaises(RateLimited, rc.guarded_write, test.api, "review", payload, rc.gh_pr.run)
            test.api._client.call.assert_called_once()
            test.api.send = original
        else:
            with rc.directory(test.target):
                rc.read_view.side_effect = [test.view] * 3 + [rc.Failure("Стоп до PATCH")]
                test.assertRaisesRegex(rc.Failure, "Стоп до PATCH", rc.guarded_write,
                                       test.api, "review", payload, rc.gh_pr.run)
                rc.read_view.side_effect = None
        test.assertEqual([m for m, _ in test.api.writes], ["POST", "POST"])
        test.api.main_sha = TIP if case in ("lag", "moved") else OLD
        if case == "moved":
            test.api.pr["base"]["sha"] = test.view["pulls"][0]["base_sha"] = TIP
        with test.operations(), rc.gh_review.locked(test.api) as journal:
            row = journal.latest(3)
            test.assertEqual(row["status"], "pending" if case in ("original", "budget") else "finishing")
            test.assertEqual(row["conclusion"], "success")
        if case in ("lag", "moved"):
            for _ in range(2):
                test.assertRaisesRegex(rc.Failure, rc.UNKNOWN, tick)
        else:
            accept("recover-review")
        if case in ("direct", "interrupted"):
            # Ветка ушла вперёд после выбора шага, но до вызова ревьюера.
            test.api.main_sha = TIP
        with rc.directory(test.target):
            args = (test.api, "review", payload, rc.gh_pr.run)
            if case in ("original", "budget"):
                test.assertRaisesRegex(rc.Failure, "Не совпадают запуск", rc.guarded_write, *args)
            elif case == "moved":
                test.assertRaisesRegex(rc.Failure, rc.STALE, rc.guarded_write, *args)
                payload["base_sha"] = TIP
                test.assertRaisesRegex(rc.Failure, rc.UNKNOWN, rc.guarded_write, *args)
            elif case in ("same", "direct"):
                result = rc.guarded_write(*args)
                test.assertEqual(result["status"], "success" if case == "same" else "failure")
            elif case == "interrupted":
                with patch.object(rc.Operations, "confirm", side_effect=rc.Failure("Обрыв между журналами")):
                    test.assertRaisesRegex(rc.Failure, "Обрыв между журналами", rc.guarded_write, *args)
            elif case == "late":
                test.api.lose = "/repos/example/work/check-runs/100"
                test.assertRaisesRegex(rc.Failure, "Нет ответа", rc.guarded_write, *args)
                test.api.main_sha = TIP
        if case in ("direct", "interrupted", "late"):
            test.assertRaisesRegex(rc.Failure, rc.UNKNOWN, tick)
            test.api.pr["base"]["sha"] = test.view["pulls"][0]["base_sha"] = TIP
            if case == "direct":
                accept("request-review")
            else:
                for _ in range(2):
                    test.assertRaisesRegex(rc.Failure, rc.UNKNOWN, tick)
        elif case == "same":
            test.assertEqual(tick(), "waiting-ci")
        elif case in ("original", "budget"):
            test.assertEqual(tick(), "waiting-worker" if case == "original" else "reconcile:recover-review")
        expected = {"same": "success", "direct": "failure", "interrupted": "failure", "late": "success"}.get(case)
        test.assertEqual(len(deliveries), 1 if case in ("lag", "moved") else 3 if case == "direct" else 2)
        with test.operations() as ops:
            test.assertEqual(ops.state["intent"] is None, case in ("same", "direct"))
            with rc.gh_review.locked(test.api) as journal:
                status = {"interrupted": "failure", "late": "pending"}.get(case, expected or row["status"])
                test.assertEqual(journal.latest(3)["status"], status)
        test.assertEqual((len(test.api.runs), len(test.api.reviews)), (1, 1))
        test.assertEqual(test.api.runs[0]["conclusion"], expected)
        test.assertEqual([m for m, _ in test.api.writes], ["POST", "POST"] + ["PATCH"] * bool(expected))

    return type("Finishing", (Reconciliation,), {"runTest": check})()


def probe(name):
    sys.path.insert(0, str(Path("hack/tests").resolve()))
    custom = {"preview": preview, "replace_before_stat": replace_before_stat, "advance": advance}
    if name.startswith("finish:"):
        custom[name] = lambda: finishing(name.split(":")[1])
    test = custom[name]() if name in custom else unittest.defaultTestLoader.loadTestsFromName(name)
    result = unittest.TestResult()
    test.run(result)
    if result.testsRun != 1 or result.skipped or result.expectedFailures or result.unexpectedSuccesses:
        raise RuntimeError("Нужен один выполненный тест")
    if not result.wasSuccessful():
        problems = result.errors + result.failures
        if len(problems) != 1:
            raise RuntimeError("Неоднозначный исход: " + str(problems))
        print(problems[0][1])
        return 1
    return 0


def run(repo, candidate):
    if sys.platform != "darwin":
        raise SystemExit("Повторите на macOS: в опыте проверяется файловый ACL.")
    env = dict(PATH="/usr/bin:/bin", GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
               GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0", TMPDIR=tempfile.gettempdir())

    def git(*args):
        return subprocess.check_output(["git", "--no-replace-objects", "-C", repo, *args], env=env)

    history = git("rev-list", "--first-parent", BASE).decode().splitlines()
    versions = {sha[:7]: sha for sha in history}
    if len(versions) != len(history) or len(history) != 32:
        raise RuntimeError("Проверьте полноту истории базового снимка")

    def trial(tests, code, name, signal=None):
        with tempfile.TemporaryDirectory() as directory:
            # Берём только обычные файлы. У обеих сторон одинаковые тесты.
            for revision, folders in ((tests, ["hack/tests"]), (code, ["hack/scripts", "hack/templates"])):
                data = git("archive", "--format=tar", revision, "--", *folders)
                with tarfile.open(fileobj=io.BytesIO(data)) as archive:
                    for item in archive:
                        if item.isfile():
                            archive.extract(item, directory, filter="data")
            cmd = [sys.executable, "-IBS", str(Path(__file__).resolve()), "--probe", name]
            result = subprocess.run(cmd, env=dict(env, HOME=directory), cwd=directory, timeout=30,
                                    text=True, capture_output=True)
        if result.stderr or result.returncode != int(signal is not None) or (
                signal is not None and signal not in result.stdout):
            raise RuntimeError((code, name, result.returncode, result.stdout, result.stderr))

    if candidate:
        if git("rev-parse", CANDIDATE + "~3").decode().strip() != BASE:
            raise RuntimeError("Нужна зафиксированная версия PR №51")
        for case in ("original", "same", "lag", "moved", "direct", "budget", "interrupted", "late",
                     "no-review", "rejected"):
            code = BASE if case == "original" else CANDIDATE
            trial(BASE, code, "finish:" + case)
            print(code[:7], case, "исход воспроизведён")
        return
    for fix, name, signal in CASES:
        sha = versions[fix]
        trial(sha, history[history.index(sha) + 1], name, signal)
        trial(sha, sha, name)
        print(fix, name.split(".")[-1], "до: отклонение, после: успех", flush=True)
    print(len(CASES), "пар: ожидаемое отклонение до исправления, успех после")


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--probe":
        sys.exit(probe(sys.argv[2]))
    if len(sys.argv) != 2 and not (len(sys.argv) == 3 and sys.argv[2] == "--pr51"):
        sys.exit("Укажите путь к проверенному локальному репозиторию с полной историей.")
    run(Path(sys.argv[1]).resolve(), len(sys.argv) == 3)
