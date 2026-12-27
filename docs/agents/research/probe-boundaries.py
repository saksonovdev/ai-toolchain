"""Контрпримеры на стыках компонентов 540da9d. Все внешние сервисы заменены."""

import fcntl
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "hack" / name) for name in ("tests", "scripts")]
from test_release import ReleaseTests, TIP, r
from test_workspace import WorkspaceTest, ws


def release_and_timer(test):
    # Тег указывает на прежний коммит. Единственное изменение между пробами — тело выпуска.
    main = "b" * 40
    test.tags.append(dict(name=r.TAG, commit=dict(sha=TIP)))
    release = dict(r.description(test.api, TIP), published_at="2026-12-21T12:00:00Z")
    test.releases.append(release)
    test.runs["check_runs"][0]["head_sha"] = main
    branch = test.get("/repos/" + test.api.repo + "/branches/main")
    branch["commit"]["sha"] = main
    with patch.object(r, "clean_main", return_value=main), patch.object(test.api, "get", return_value=branch), \
            patch.object(ws, "pending", return_value=None), patch.object(ws, "oc") as timer:
        for changed in (False, True):
            if changed:
                release["body"] = "Другие материалы"
            report = r.run(test.api, "release-check", {})
            test.assertIs(report["tracking"], changed)
            state = dict(last_main=main, enabled=True, timer="timer")
            timer.reset_mock()
            result = ws.tick(test.api, state, main)
            test.assertEqual(result, "finished")
            timer.assert_called_once_with("post", ws.AUTOMATION + "/timer/pause")
            print("changed", changed, "tracking", report["tracking"], "tick", result, "pause", timer.call_count)
    test.api.send.assert_not_called()


def interrupted_observer(test):
    store = test.setup_status()
    client = Mock()
    client.pages.return_value = []
    with patch.object(ws.flow.gh_issues, "run", return_value=[]) as queue, \
            patch.object(ws, "notify", side_effect=[None, ws.Failure("Нет ответа")]) as notify:
        test.assertRaisesRegex(ws.Failure, "Нет ответа", ws.configure, "tick", client, "abc")
        test.assertEqual([c.args[1] for c in notify.call_args_list], ["PlanAgent", "ReleaseAgent"])
        state = store.snapshot()[0]
        test.assertEqual(state["sending"], "ReleaseAgent")
        for _ in range(2):
            test.assertRaisesRegex(ws.Failure, "незавершённую отправку", ws.configure, "tick", client, "abc")
        test.assertEqual(notify.call_count, 2)
        test.assertEqual(queue.call_count, 1)
        print("sending", state["sending"], "ticks 3 queue", queue.call_count, "notifications", notify.call_count)


def interrupted_pause(test):
    """Хост уже остановил расписание. Ответ не дошёл до сохранения в workspace."""
    store = test.setup_status()
    timer, = test.entries
    client = Mock()
    client.pages.return_value = [dict(tag_name=r.TAG, draft=False, prerelease=False, published_at="now")]
    path = ws.AUTOMATION + "/" + timer["id"] + "/pause"
    accepted = []

    def host(method, route, body=None):
        if (method, route) == ("post", path):
            accepted.append(timer["id"])
            timer["status"] = "paused"
            raise ws.Failure("Обрыв после паузы")
        return test.oc(method, route, body)

    with patch.object(ws, "oc", side_effect=host), patch.object(ws, "notify"), \
            patch.object(ws.flow.gh_issues, "run", return_value=[]), patch.object(ws, "pending", return_value=None):
        test.assertRaisesRegex(ws.Failure, "Обрыв после паузы", ws.configure, "tick", client, "abc")
        snapshot = store.snapshot()[0]
        test.assertEqual((snapshot["timer"], snapshot["sending"], snapshot["enabled"]), (timer["id"], "pause", False))
        # Статус можно получить извне, но чтение само не закрывает операцию.
        report = ws.configure("status", None, "abc")
        test.assertEqual((report["timer"], report["status"]), (timer["id"], "paused"))
        test.assertEqual(store.snapshot()[0], snapshot)
        test.assertEqual(accepted, [timer["id"]])
        print("pause accepted", len(accepted), "host", report["status"], "sending", snapshot["sending"])


def lock_identity(test):
    # Независимый процесс открывает файл по имени после замены снимка.
    probe = """import fcntl, sys
with open(sys.argv[1], 'r+') as handle:
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        sys.exit(3)
"""
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        manifest = root / "state"
        for name, result in (("state", 0), ("lock", 3)):
            path = root / name
            with path.open("w+") as handle:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                staged = root / "new"
                staged.write_text("next")
                staged.replace(manifest)
                other = subprocess.run([sys.executable, "-IBS", "-c", probe, path], timeout=10)
                test.assertEqual(other.returncode, result)
                print("locked", name, "second writer admitted", other.returncode == 0)


def main():
    if sys.platform != "darwin":
        sys.exit("Повторите на macOS: в опыте проверяется файловый ACL.")
    for fixture, check in ((ReleaseTests, release_and_timer), (WorkspaceTest, interrupted_observer),
                           (WorkspaceTest, interrupted_pause), (unittest.TestCase, lock_identity)):
        case = type("Probe", (fixture,), {"runTest": check})()
        case.debug()


if __name__ == "__main__":
    main()
