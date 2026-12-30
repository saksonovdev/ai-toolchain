import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "scripts"), *sys.path]):
    import backlog as board
    import gh_issues
    from local_config import Failure


ITEM = dict(id=70, title="Проверка", state="open", specs=[], url="https://github.com/example/work/issues/7")


class Import(unittest.TestCase):
    def test_complete_public_projection(self):
        api = Mock(repo="example/work", repo_id=11)
        repo = dict(id=11, full_name=api.repo, private=False, open_issues_count=3)
        issue = dict(ITEM, number=7, html_url=ITEM["url"], body="private\nopenspec/changes/add-example/")
        api.get.return_value = repo
        api.pages.return_value = [issue, dict(issue, number=15), dict(issue, number=6, pull_request={})]
        data = dict(repo=api.repo, known={})
        result = gh_issues.run(api, "backlog-issues", data)
        self.assertEqual(result, {"7": dict(ITEM, specs=[
            "https://github.com/example/work/tree/main/openspec/changes/add-example"])})
        repo["open_issues_count"] = 4
        with self.assertRaises(Failure):
            gh_issues.run(api, "backlog-issues", data)
        data["known"] = {"7": 70}
        api.pages.return_value = []
        repo["open_issues_count"] = 0
        for invalid in [issue, dict(issue, state="closed", id=71), dict(issue, state="closed", title="~/local")]:
            api.get.side_effect = [repo, invalid]
            with self.assertRaises(Failure):
                gh_issues.run(api, "backlog-issues", data)
        api.get.side_effect = [repo, dict(issue, state="closed")]
        self.assertEqual(gh_issues.run(api, "backlog-issues", data)["7"]["state"], "closed")


class Board(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        tmp = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        stack.enter_context(patch.dict(os.environ, {"PATH": os.environ["PATH"], "HOME": str(tmp)}, clear=True))
        stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        remote = tmp / "remote"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", remote], check=True)
        stack.enter_context(patch.object(board, "BOARD", tmp / "plan"))
        stack.enter_context(patch.object(board, "origin", return_value=str(remote)))
        self.source = stack.enter_context(patch.object(board, "read_issues", return_value={"7": ITEM}))
        real = board.run

        def fake(*args, **kwargs):
            if args[0] == "gitleaks":
                if self.secret:
                    raise subprocess.CalledProcessError(1, args)
                return ""
            return real(*args, **kwargs)

        self.secret = False
        stack.enter_context(patch.object(board, "run", side_effect=fake))
        board.main("init")
        board.git("config", "user.name", "Test")
        board.git("config", "user.email", "test@example.org")
        self.card = board.BOARD / "backlog/tasks/task-7 - GitHub.md"

    def preview(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            board.main("sync")
        return out.getvalue().strip().split("CONFIRM=")[-1]

    def test_sync_conflicts_and_manual_fields(self):
        token = self.preview()
        self.assertFalse(self.card.exists())
        self.source.side_effect = [{"7": ITEM}, {"7": dict(ITEM, title="Другое")}]
        with self.assertRaises(ValueError):
            board.main("sync", token)
        self.source.side_effect = None
        board.main("sync", token)
        self.assertEqual(self.preview(), "План актуален.")
        values = dict(priority="high", dependencies=["TASK-8"], milestone="m-1", ordinal=23)
        self.card.write_text(self.card.read_text().replace("dependencies: []", "\n".join(
            f"{k}: {json.dumps(v)}" for k, v in values.items())))
        self.source.return_value = {"7": dict(ITEM, title="Новое", state="closed")}
        token = self.preview()
        self.card.write_text(self.card.read_text() + "\n")
        with self.assertRaises(ValueError):
            board.main("sync", token)
        board.main("sync", self.preview())
        state = board.files()
        meta = board.cards(state, json.loads(state[board.INDEX]))["7"][1]
        self.assertEqual(meta["status"], "Done")
        self.assertTrue(values.items() <= meta.items())
        self.card.write_text(self.card.read_text().replace("Новое", "Ручное"))
        with self.assertRaises(ValueError):
            self.preview()

    def test_concurrent_edit_during_batch_keeps_cards_and_registry_consistent(self):
        self.source.return_value = {"7": ITEM, "8": dict(ITEM, id=80, url=ITEM["url"][:-1] + "8")}
        board.main("sync", self.preview())
        before = board.files()
        second = self.card.with_name("task-8 - GitHub.md")
        self.source.return_value = {k: dict(v, title="Новое " + k)
                                    for k, v in self.source.return_value.items()}
        token = self.preview()
        write = Path.write_bytes
        note = "\nЗаметка редактора\n"

        def edit_after_first(path, data):
            result = write(path, data)
            if path.name == self.card.name:
                second.write_text(second.read_text() + note)
            return result

        with patch.object(Path, "write_bytes", edit_after_first), self.assertRaises(ValueError):
            board.main("sync", token)
        before[second.relative_to(board.BOARD).as_posix()] += note
        self.assertEqual(board.files(), before)
        self.assertRegex(self.preview(), r"^[0-9a-f]{64}$")

    def test_edit_between_last_check_and_exchange(self):
        board.main("sync", self.preview())
        before = board.files()
        self.source.return_value = {"7": dict(ITEM, title="Переименование")}
        token = self.preview()
        exchange = board.exchange
        note = "\nЗаметка при обмене\n"
        first = True

        def race(live, staged):
            nonlocal first
            if first:
                first = False
                self.card.write_text(self.card.read_text() + note)
            exchange(live, staged)

        with patch.object(board, "exchange", race), self.assertRaises(ValueError):
            board.main("sync", token)
        before[self.card.relative_to(board.BOARD).as_posix()] += note
        self.assertEqual(board.files(), before)
        board.main("sync", self.preview())
        self.assertTrue(self.card.read_text().endswith(note))

    def test_keep_both_versions_if_edited_on_both_sides_of_exchange(self):
        board.main("sync", self.preview())
        self.source.return_value = {"7": dict(ITEM, title="Переименование")}
        token = self.preview()
        exchange = board.exchange

        def race(live, staged):
            self.card.write_text(self.card.read_text() + "\nПервая заметка\n")
            exchange(live, staged)
            self.card.write_text(self.card.read_text() + "\nВторая заметка\n")

        with patch.object(board, "exchange", race), contextlib.redirect_stderr(io.StringIO()), \
                self.assertRaisesRegex(ValueError, "обе версии"):
            board.main("sync", token)
        saved, = (board.BOARD / ".git").glob("backlog-*/backlog/tasks/*.md")
        self.assertIn("Первая заметка", saved.read_text())
        self.assertIn("Вторая заметка", self.card.read_text())

    def test_isolated_publication(self):
        board.main("sync", self.preview())
        token = board.digest(board.EMPTY, board.EMPTY, board.files())
        self.secret = True
        with self.assertRaises(subprocess.CalledProcessError):
            board.main("commit", token)
        self.secret = False
        board.main("commit", token)
        with self.assertRaises(ValueError):
            board.main("push", token)
        with self.assertRaises(subprocess.CalledProcessError):
            subprocess.run(["git", "push", "origin", f"{board.head()}:{board.REF}"],
                           cwd=board.BOARD, check=True, stderr=subprocess.PIPE,
                           env=dict(os.environ, BACKLOG_HEAD=board.head(), BACKLOG_REMOTE="1" * 40))
        self.assertEqual(board.remote(), board.EMPTY)
        board.main("push", board.digest(board.head(), board.EMPTY, board.files()))
        self.assertEqual(board.remote(), board.head())
        self.assertEqual(board.git("ls-remote", "--refs", "origin"), board.head() + "\t" + board.REF)
        with patch.object(board, "BOARD", board.BOARD.with_name("second")):
            board.main("init")
            self.assertEqual(board.head(), board.remote())

    def test_unexpected_files_and_branch(self):
        path = board.BOARD / "AGENTS.md"
        path.write_text("test")
        with self.assertRaises(ValueError):
            board.main("check")
        path.unlink()
        path.symlink_to(board.CONFIG)
        with self.assertRaises(ValueError):
            board.main("check")
        path.unlink()
        board.git("symbolic-ref", "HEAD", "refs/heads/main")
        with self.assertRaises(ValueError):
            board.main("sync")
