import json
from pathlib import Path
import shutil
import subprocess
import unittest


class TaskNames(unittest.TestCase):
    @unittest.skipUnless(shutil.which("task"), "Нужен Task")
    def test_project_commands(self):
        root = Path(__file__).resolve().parents[2]
        rows = json.loads(subprocess.check_output(["task", "--list", "--json"], cwd=root))["tasks"]
        self.assertIn("gh:issue:resolve-thread", {row["name"] for row in rows})
        board = {"backlog:" + name for name in
                 "init board browser list ready flow sync check commit push".split()}
        self.assertEqual({row["name"] for row in rows if row["name"].startswith("backlog:")}, board)
        for row in rows:
            self.assertFalse(row.get("aliases"), row["name"])
            if row["name"] not in {"default", "lint"} | board:
                self.assertRegex(row["name"], r"^[a-z]+:[a-z-]+:[a-z-]+$")
