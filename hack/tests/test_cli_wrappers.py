"""Проверка обёрток без обращений к API и Keychain."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


class Wrappers(unittest.TestCase):
    def test_shared_environment_and_arguments(self):
        with tempfile.TemporaryDirectory(prefix="cli test ") as temp:
            root = Path(temp).resolve()
            scripts = root / "my scripts"
            scripts.mkdir()
            for wrapper in ("python-cli.sh", "gh-cli.sh", "tg-cli.sh"):
                shutil.copy(Path(__file__).resolve().parents[1] / "scripts" / wrapper, scripts)
            venv = scripts / ".venv"
            for cli in ("gh-cli", "tg-cli"):
                (scripts / (cli + ".py")).write_text(
                    "import json, os, sys\n"
                    "print(json.dumps([sys.prefix, os.getcwd(), os.environ['HTTP_PROXY'], "
                    "sys.flags.isolated, sys.dont_write_bytecode, sys.argv]))\n"
                    "sys.exit(17)\n")
                args = ["status", "", "two words", "*"]
                result = subprocess.run(
                    ["sh", scripts / (cli + ".sh"), *args], cwd=root,
                    env={"PATH": os.environ["PATH"], "HOME": temp, "HTTP_PROXY": "http://example.invalid"},
                    capture_output=True, text=True)
                self.assertEqual(result.returncode, 17, result.stderr)
                self.assertEqual(json.loads(result.stdout), [
                    str(venv), str(root), "http://example.invalid", 1, True,
                    [str(scripts / (cli + ".py")), *args]])
                self.assertFalse((venv / "bin/pip").exists())
                if cli == "gh-cli":
                    stamp = (venv / "pyvenv.cfg").stat().st_mtime_ns
                else:
                    self.assertEqual((venv / "pyvenv.cfg").stat().st_mtime_ns, stamp)
