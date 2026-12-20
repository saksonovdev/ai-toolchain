import importlib.util
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


SPEC = importlib.util.spec_from_file_location(
    "local_config", Path(__file__).resolve().parents[1] / "scripts" / "local_config.py",
)
local = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(local)

BASE = Path(".local/config/example-service")
MANIFEST = BASE / "manifest.json"
LOCK = BASE / "manifest.json.lock"
PAIR = "bots/123/channels/-456/instructions.md"
CFG = {"schema_version": 2, "bots": [{"bot_id": "123"}, {"bot_id": "789"}],
       "context": {"note": "текст" * 4096, "inactive": [{"value": False}]}}


def git(*args):
    subprocess.run(
        ["/usr/bin/git", "-c", "core.hooksPath=/dev/null", *args],
        env={"PATH": "/usr/bin:/bin", "HOME": os.getcwd(), "GIT_CONFIG_NOSYSTEM": "1",
             "GIT_CONFIG_GLOBAL": "/dev/null"},
        check=True, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )


class LocalConfigTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(tmp.name)
        git("init", "--template=")
        self.ignore = Path(".gitignore")
        self.ignore.write_text("/.local/\n")
        self.store = local.Store("example-service")

    def save(self, previous=None, cfg=CFG):
        with self.store.locked() as lock, self.store.stage(cfg, previous, lock) as pending:
            self.assertFalse(pending.installed)
            pending.install()
            self.assertTrue(pending.installed)
        self.assertFalse(list(BASE.glob(".tmp.*")))

    def test_snapshot_never_creates_directories_or_lock(self):
        self.assertEqual(self.store.snapshot(), (None, None))
        self.store.check_instruction(PAIR)
        self.assertFalse(Path(".local").exists())
        self.save()
        LOCK.unlink()
        before = MANIFEST.stat()
        self.assertEqual(self.store.snapshot()[0], CFG)
        self.assertEqual(local.version(MANIFEST.stat()), local.version(before))
        self.assertFalse(LOCK.exists())
        self.assertEqual(stat.S_IMODE(before.st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(BASE.stat().st_mode), 0o700)

    def test_no_checkout_subdirectory_missing_ignore_and_tracked_alias(self):
        Path("nested").mkdir()
        os.chdir("nested")
        with self.assertRaises(local.Failure):
            self.store.snapshot()
        os.chdir("..")
        self.ignore.write_text("/.local/config/\n")
        with self.assertRaises(local.Failure):
            self.save()
        self.assertFalse(Path(".local").exists())
        self.ignore.write_text("/.local/\n")
        Path(".LOCAL").mkdir()
        Path(".LOCAL/other").touch()
        git("add", "-f", ".LOCAL/other")
        with self.assertRaisesRegex(local.Failure, "индекс"):
            self.store.snapshot()
        with self.assertRaises(local.Failure):
            self.store.create_instruction(PAIR, b"test")
        self.assertFalse(BASE.exists())

    def test_services_are_isolated_and_names_are_safe(self):
        for name in (None, "", ".", "..", "/tmp", "../other", "a/b", "a\\b", "a\0", "A"):
            with self.subTest(name=name), self.assertRaises(local.Failure):
                local.Store(name)
        self.assertFalse(Path(".local").exists())
        self.save()
        other = local.Store("another_service")
        self.assertEqual(other.snapshot(), (None, None))
        other.create_instruction("projects/demo/instructions.md", b"note")
        self.assertFalse(self.store.check_instruction("projects/demo/instructions.md"))
        self.assertEqual(self.store.snapshot()[0], CFG)

    def test_ignore_exception_cannot_expose_manifest_or_templates(self):
        BASE.mkdir(parents=True)
        self.ignore.write_text("/.local/*\n!/.local/config/\n")
        with self.assertRaises(local.Failure):
            self.save()
        with self.assertRaises(local.Failure):
            self.store.create_instruction(PAIR, b"test")
        self.assertFalse(list(BASE.iterdir()))

    def test_extensions_do_not_silently_lose_numeric_precision(self):
        self.save()
        for raw in (b"1e-400", b"9007199254740993.0", b"1.00000000000000001"):
            data = b'{"context":{"value":' + raw + b'},"inactive":{"value":' + raw + b'}}'
            MANIFEST.write_bytes(data)
            with self.subTest(raw=raw), self.assertRaises(local.Failure):
                self.store.snapshot()
            self.assertEqual(MANIFEST.read_bytes(), data)
        data = b'{"context":[0.1,1.25,1e-20,9007199254740993]}'
        self.assertEqual(local.decode(data)["context"], [0.1, 1.25, 1e-20, 9007199254740993])

    def test_malformed_json_never_echoes_data(self):
        BASE.mkdir(parents=True)
        MANIFEST.touch(mode=0o600)
        for raw in (b'{"marker":{"a":0,"\\u0061":1}}', b'["marker"]', b'{"marker":NaN}',
                    b'{"marker":1e999}', b'{"marker":"\xff"}', b'{"marker":}', b"null"):
            MANIFEST.write_bytes(raw)
            with self.subTest(raw=raw), self.assertRaises(local.Failure) as error:
                self.store.snapshot()
            self.assertNotIn("marker", str(error.exception))
            self.assertEqual(MANIFEST.read_bytes(), raw)

    def test_unsafe_components_and_links(self):
        Path("outside").mkdir()
        for path in (Path(".local"), BASE.parent, BASE, MANIFEST):
            path.symlink_to(Path("outside").absolute())
            with self.assertRaises(local.Failure):
                self.store.snapshot()
            path.unlink()
            if path != MANIFEST:
                path.mkdir()
        BASE.chmod(0o777)
        with self.assertRaises(local.Failure):
            self.save()
        BASE.chmod(0o700)
        self.save()
        MANIFEST.chmod(0o644)
        with self.assertRaises(local.Failure):
            self.store.snapshot()
        MANIFEST.chmod(0o600)
        os.link(MANIFEST, "other")
        with self.assertRaises(local.Failure):
            self.store.snapshot()
        self.assertEqual(list(Path("outside").iterdir()), [])

    def test_lock_exclusive_private_and_not_redirectable(self):
        with self.store.locked():
            with self.assertRaisesRegex(local.Failure, "другом процессе"), self.store.locked():
                self.fail()
        LOCK.chmod(0o644)
        with self.assertRaises(local.Failure), self.store.locked():
            self.fail()
        LOCK.unlink()
        LOCK.symlink_to("missing")
        with self.assertRaises(local.Failure), self.store.locked():
            self.fail()
        self.assertFalse(MANIFEST.exists())

    def test_stale_snapshot_and_atomic_replace(self):
        self.save()
        cfg, previous = self.store.snapshot()
        cfg["bots"].reverse()
        with MANIFEST.open("rb") as old:
            self.save(previous, cfg)
            self.assertEqual(local.decode(old.read()), CFG)
        with self.assertRaises(local.Failure):
            self.save(previous)
        self.assertEqual(self.store.snapshot()[0], cfg)

    def test_recheck_before_install_and_cleanup_only_own_temp(self):
        for change in ("manifest", "lock", "directory", "ignore", "temp"):
            with self.subTest(change=change), self.store.locked() as lock:
                with self.store.stage(CFG, None, lock) as pending:
                    temp, = BASE.glob(".tmp.*")
                    self.assertEqual(stat.S_IMODE(temp.stat().st_mode), 0o600)
                    if change == "manifest":
                        MANIFEST.write_bytes(b"other")
                    elif change == "lock":
                        LOCK.unlink()
                        LOCK.touch(mode=0o600)
                    elif change == "directory":
                        BASE.rename("old")
                        BASE.mkdir()
                    elif change == "ignore":
                        self.ignore.write_text("")
                    elif change == "temp":
                        temp.unlink()
                        temp.write_bytes(b"other")
                    with self.assertRaises(local.Failure):
                        pending.install()
                    self.assertFalse(pending.installed)
                if change == "manifest":
                    self.assertEqual(MANIFEST.read_bytes(), b"other")
                    MANIFEST.unlink()
                if change == "temp":
                    self.assertEqual(temp.read_bytes(), b"other")
                    temp.unlink()
                self.assertFalse(MANIFEST.exists())
                self.assertFalse(list(Path(".").rglob(".tmp.*")))
                self.ignore.write_text("/.local/\n")

    def test_failed_write_cleans_private_temp(self):
        with patch.object(os, "fsync", side_effect=OSError("marker")):
            with self.assertRaises(local.Failure) as error:
                self.save()
        self.assertNotIn("marker", str(error.exception))
        self.assertFalse(MANIFEST.exists())
        self.assertFalse(list(BASE.glob(".tmp.*")))

    def test_install_visible_before_stage_exit_even_if_caller_interrupted(self):
        previous = None
        for cfg in (CFG, {"schema_version": 2}):
            with self.assertRaises(KeyboardInterrupt), self.store.locked() as lock:
                with self.store.stage(cfg, previous, lock) as pending:
                    pending.install()
                    actual, previous = self.store.snapshot()
                    self.assertEqual(actual, cfg)
                    raise KeyboardInterrupt
            self.assertTrue(pending.installed)
            self.assertFalse(list(BASE.glob(".tmp.*")))

    def test_new_manifest_and_changed_index_never_overwritten(self):
        link = os.link

        def concurrent(*args, **kwargs):
            MANIFEST.write_bytes(b"other")
            link(*args, **kwargs)

        with self.store.locked() as lock, self.store.stage(CFG, None, lock) as pending:
            with patch.object(os, "link", side_effect=concurrent), self.assertRaises(local.Failure):
                pending.install()
            self.assertFalse(pending.installed)
        self.assertEqual(MANIFEST.read_bytes(), b"other")
        MANIFEST.unlink()
        with self.store.locked() as lock, self.store.stage(CFG, None, lock) as pending:
            git("add", "-f", str(LOCK))
            with self.assertRaisesRegex(local.Failure, "индекс"):
                pending.install()
            self.assertFalse(pending.installed)
        self.assertFalse(MANIFEST.exists())

    @unittest.skipUnless(sys.platform == "darwin", "ACL Darwin")
    def test_darwin_acl_rejected_on_file_and_directory(self):
        self.save()
        for path in (MANIFEST, BASE):
            subprocess.run(
                ["/bin/chmod", "+a", "group:everyone allow read", str(path)], check=True,
            )
            with self.assertRaisesRegex(local.Failure, "расширенный ACL"):
                self.store.snapshot()
            subprocess.run(["/bin/chmod", "-N", str(path)], check=True)

    def test_acl_rejected_before_writing_temp(self):
        def has_acl(fd):
            info = os.fstat(fd)
            if stat.S_ISREG(info.st_mode) and not os.path.samestat(info, LOCK.stat()):
                self.assertEqual(info.st_size, 0)
                return True
            return False

        with self.store.locked() as lock, patch.object(sys, "platform", "darwin"), \
                patch.object(local, "extended_acl", side_effect=has_acl):
            with self.assertRaisesRegex(local.Failure, "расширенный ACL"), self.store.stage(CFG, None, lock):
                self.fail()
        self.assertFalse(list(BASE.glob(".tmp.*")))

    def test_instruction_preflight_and_exclusive_creation(self):
        for name in ("bots/123/instructions.md", "channels/-456/instructions.md", PAIR):
            target = BASE / "instructions" / name
            self.store.check_instruction(name)
            self.assertFalse(target.parent.exists())
            self.store.create_instruction(name, b"first")
            self.store.create_instruction(name, b"second")
            self.assertEqual(target.read_bytes(), b"first")
            target.unlink()
            target.symlink_to("missing")
            with self.assertRaises(local.Failure):
                self.store.check_instruction(name)
            target.unlink()

    def test_instruction_escape_and_unsafe_parent_rejected(self):
        for name in ("/" + PAIR, "../" + PAIR, PAIR.replace("123", ""), PAIR.replace("-456", ".."),
                     "a/manifest.json", "a/./instructions.md", "a\\b/instructions.md"):
            with self.assertRaises(local.Failure):
                self.store.check_instruction(name)
        BASE.mkdir(parents=True)
        Path("outside").mkdir()
        (BASE / "instructions").symlink_to(Path("outside").absolute())
        with self.assertRaises(local.Failure):
            self.store.check_instruction(PAIR)
        with self.assertRaises(local.Failure):
            self.store.create_instruction(PAIR, b"test")
        self.assertEqual(list(Path("outside").iterdir()), [])

    def test_concurrent_instruction_wins_and_failure_leaves_no_partial_file(self):
        target = BASE / "instructions" / PAIR
        with patch.object(os, "fsync", side_effect=OSError), self.assertRaises(local.Failure):
            self.store.create_instruction(PAIR, b"new")
        self.assertFalse(target.exists())
        link = os.link

        def concurrent(*args, **kwargs):
            target.write_bytes(b"other")
            link(*args, **kwargs)

        with patch.object(os, "link", side_effect=concurrent):
            self.store.create_instruction(PAIR, b"new")
        self.assertEqual(target.read_bytes(), b"other")
        self.assertEqual(list(target.parent.iterdir()), [target])


if __name__ == "__main__":
    unittest.main()
