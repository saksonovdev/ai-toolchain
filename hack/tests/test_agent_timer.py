"""Контракт между шаблоном OpenCode Automations и доверенной копией CLI."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


HACK = Path(__file__).resolve().parents[1]


class AgentTimerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.work = root / "work tree"
        self.work.mkdir()
        self.trusted = root / "trusted tree"
        scripts = self.trusted / "hack/scripts"
        scripts.mkdir(parents=True)
        self.wrapper = scripts / "agent-cli.sh"
        shutil.copyfile(HACK / "scripts" / self.wrapper.name, self.wrapper)
        (scripts / "python-cli.sh").write_text(
            'test "$1" = agent-cli.py || exit 3\n'
            'shift\npwd -P\nprintf "%s\\\\n" "$@"\nexit "${RESULT:-0}"\n'
        )

    def invoke(self, *args, result=0):
        return subprocess.run(
            args, cwd=self.trusted, env={"PATH": "/bin:/usr/bin", "RESULT": str(result)},
            capture_output=True, text=True, timeout=5,
        )

    def test_timer_preview(self):
        config = json.loads((HACK / "templates/agents/implement-issue.json").read_text())
        self.assertEqual(config["name"], "ai-toolchain:implement-issue")
        self.assertEqual(config["trigger"], {"type": "every", "every": "15 minutes"})
        self.assertEqual(config["action"]["type"], "shell")
        command = config["action"]["command"].replace("/ABSOLUTE/TRUSTED", str(self.trusted))
        command = command.replace("/ABSOLUTE/WORK", str(self.work)).replace("REPOSITORY_ID", "123")
        proc = self.invoke("/bin/sh", "-c", command)
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(proc.stdout.splitlines(), [str(self.work), "select-issue", "123"])

    def test_check_main_preserves_failure(self):
        proc = self.invoke("/bin/sh", self.wrapper, "verify-checkouts", self.work, "123", result=1)
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(proc.stdout.splitlines(), [str(self.work), "verify-checkouts", "123"])

    def test_run_preserves_failure(self):
        proc = self.invoke("/bin/sh", self.wrapper, "implement-issue", self.work, "123", result=7)
        self.assertEqual(proc.returncode, 7)
        self.assertEqual(proc.stdout.splitlines(), [str(self.work), "implement-issue", "123"])

    def test_reject_unsafe_configuration(self):
        alias = self.work.parent / "alias"
        alias.symlink_to(self.trusted)
        for args in (
            ("implement-issue", alias, "123"), ("implement-issue", ".", "123"),
            ("select-issue", self.work, "01"), ("select-issue", self.work, "REPOSITORY_ID"),
            ("attempt-status", self.work),
        ):
            with self.subTest(args=args):
                proc = self.invoke("/bin/sh", self.wrapper, *args)
                self.assertNotEqual(proc.returncode, 0)
                self.assertFalse(proc.stdout)

    def test_task_routes_each_action_from_trusted_tree(self):
        project = HACK.parent
        shutil.copyfile(project / "Taskfile.yml", self.trusted / "Taskfile.yml")
        shutil.copytree(project / ".tasks", self.trusted / ".tasks")
        # В Actions Task добавляет аннотацию ошибки в stdout. Проверяем
        # обычный вывод локального диспетчера в изолированном окружении.
        env = dict(PATH=os.environ["PATH"], HOME=str(self.trusted), AGENT_WORK=str(self.work),
                   AGENT_REPO_ID="123", AGENT_ATTEMPT="a" * 32)
        for task, action in (
            ("issue:select", "select-issue"), ("attempt:status", "attempt-status"),
            ("issue:implement", "implement-issue"), ("checkout:verify", "verify-checkouts"),
            ("attempt:acknowledge", "acknowledge-attempt"),
        ):
            cmd = ["task", "agent:" + task]
            expected = [str(self.work), action, "123"]
            if action == "acknowledge-attempt":
                blocked = subprocess.run(cmd, cwd=self.trusted, env=env, capture_output=True, timeout=10)
                self.assertNotEqual(blocked.returncode, 0)
                self.assertFalse(blocked.stdout)
                cmd.extend(["--", "confirm"])
                expected.extend([env["AGENT_ATTEMPT"], "confirm"])
            result = subprocess.run(cmd, cwd=self.trusted, env=env, capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.splitlines(), expected)
