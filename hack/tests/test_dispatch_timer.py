"""Контракт между шаблоном OpenCode Automations и доверенной копией CLI."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


HACK = Path(__file__).resolve().parents[1]


class DispatchTimerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.work = root / "work tree"
        self.work.mkdir()
        self.trusted = root / "trusted tree"
        scripts = self.trusted / "hack/scripts"
        scripts.mkdir(parents=True)
        self.wrapper = scripts / "dispatch-issue.sh"
        shutil.copyfile(HACK / "scripts" / self.wrapper.name, self.wrapper)
        (scripts / "gh-cli.sh").write_text(
            'test "$#" = 1 && test "$1" = dispatch || exit 3\n'
            'pwd -P\ncat\nexit "${RESULT:-0}"\n'
        )

    def invoke(self, *args, result=0):
        return subprocess.run(
            args, cwd=self.trusted, env={"PATH": "/bin:/usr/bin", "RESULT": str(result)},
            capture_output=True, text=True, timeout=5,
        )

    def test_timer_preview(self):
        config = json.loads((HACK / "templates/github/implement-issue.json").read_text())
        self.assertEqual(config["name"], "ai-toolchain:implement-issue")
        self.assertEqual(config["trigger"], {"type": "every", "every": "15 minutes"})
        self.assertEqual(config["action"]["type"], "shell")
        command = config["action"]["command"].replace("/ABSOLUTE/TRUSTED", str(self.trusted))
        command = command.replace("/ABSOLUTE/WORK", str(self.work)).replace("REPOSITORY_ID", "123")
        proc = self.invoke("/bin/sh", "-c", command)
        self.assertEqual(proc.returncode, 0)
        directory, payload = proc.stdout.splitlines()
        self.assertEqual(directory, str(self.work))
        self.assertEqual(json.loads(payload), {"mode": "preview", "repo_id": 123})

    def test_check_main_preserves_failure(self):
        proc = self.invoke("/bin/sh", self.wrapper, self.work, "123", "check-main", result=1)
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(json.loads(proc.stdout.splitlines()[1]), {"mode": "check-main", "repo_id": 123})

    def test_run_preserves_failure(self):
        proc = self.invoke("/bin/sh", self.wrapper, self.work, "123", "run", result=7)
        self.assertEqual(proc.returncode, 7)
        self.assertEqual(json.loads(proc.stdout.splitlines()[1]), {"mode": "run", "repo_id": 123})

    def test_reject_unsafe_configuration(self):
        alias = self.work.parent / "alias"
        alias.symlink_to(self.trusted)
        for args in (
            (alias, "123", "run"), (".", "123", "run"), (self.work, "01", "run"),
            (self.work, "REPOSITORY_ID", "preview"), (self.work, "123", "ack"),
            (self.work, "123", "run", "extra"),
        ):
            with self.subTest(args=args):
                proc = self.invoke("/bin/sh", self.wrapper, *args)
                self.assertNotEqual(proc.returncode, 0)
                self.assertFalse(proc.stdout)
