"""Синтетическая рабочая копия, изолированные Git, Keychain и Bot API."""

from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
import hashlib
import http.client
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
import uuid


HACK = Path(__file__).resolve().parents[1]
A, B, C = "-1000000000001", "-1000000000002", "-1000000000003"
BASE = Path(".local/config/telegram")
MANIFEST = BASE / "manifest.json"
RULES = BASE / "instructions"
SERVICE = "ai-toolchain.telegram"
PRIVATE = "synthetic-not-for-output"


def account(number):
    return str(uuid.UUID(int=int(number)))


def bot(number, default=True, queue=()):
    return {
        "bot_id": number, "username": "bot" + number, "default": default,
        "pending_channels": list(queue),
        "credentials": {
            "provider": "macos_keychain",
            "macos_keychain": {"service": SERVICE, "account": account(number)},
            "inactive": {"arbitrary": [PRIVATE]},
        },
    }


def config(*bots, pairs=()):
    return {
        "schema_version": 2, "bots": list(bots), "context": {"nested": [PRIVATE]},
        "channels": {chat: {"username": "former"} for _, chat, _ in pairs},
        "bindings": [{"bot_id": n, "chat_id": c, "mode": m} for n, c, m in pairs],
    }


def paths(number, chat):
    return {f"bots/{number}/instructions.md", f"channels/{chat}/instructions.md",
            f"bots/{number}/channels/{chat}/instructions.md"}


def load_cli():
    spec = importlib.util.spec_from_file_location("tg_cli", Path("hack/scripts/tg-cli.py").resolve())
    cli = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {"tg_cli": cli}), patch.object(sys, "path", sys.path.copy()):
        sys.modules.pop("local_config", None)
        sys.modules.pop("http_transport", None)
        spec.loader.exec_module(cli)
    return cli


class Services:
    def __init__(self):
        self.calls = []
        self.keys = {account(n): n for n in ("11", "22")}
        self.tokens = []
        self.names = {}
        self.events = []
        self.unavailable = set()
        self.readonly = set()
        self.left = set()
        self.fail_find = set()
        self.webhook = False
        self.owner = {"@alpha": A, "@beta": B}

    def security(self, args, **kw):
        executable, command, _, service, _, key, *rest = args
        action = command.split("-")[0]
        assert executable == "/usr/bin/security" and service == SERVICE
        assert rest == ([] if action == "delete" else ["-w"])
        assert PRIVATE not in str(args) and kw["stderr"] == subprocess.DEVNULL
        self.calls.append((action, key))
        output = b""
        if action == "add":
            if key in self.keys:
                return SimpleNamespace(returncode=1, stdout=b"")
            self.keys[key] = self.tokens.pop(0)
        elif action == "delete":
            del self.keys[key]
        else:
            assert action == "find"
            if key in self.fail_find:
                return SimpleNamespace(returncode=1, stdout=b"")
            output = f"{self.keys[key]}:{PRIVATE}\n".encode()
        return SimpleNamespace(returncode=0, stdout=output)

    def connection(self, host, timeout):
        assert host == "api.telegram.org" and timeout > 0
        return self

    def request(self, verb, path):
        assert verb == "GET"
        url = urlsplit(path)
        _, key, method = url.path.split("/")
        n = key[3:].split(":")[0]
        params = {k: v[0] for k, v in parse_qs(url.query).items()}
        self.calls.append((method, n, params))
        self.code = 200
        user = {"id": int(n), "is_bot": True, "username": self.names.get(n, "bot" + n)}
        if method == "getMe":
            self.result = user
        elif method == "getUpdates":
            assert params == {"limit": "100", "timeout": "0"}
            if self.webhook:
                self.code = 409
            self.result = self.events
        elif method == "getWebhookInfo":
            self.result = {"url": PRIVATE}
        elif method == "getChat":
            wanted = params["chat_id"].lower()
            chat = self.owner.get(wanted, wanted)
            if chat in self.unavailable or chat.startswith("@"):
                self.code = 400
                self.result = None
                return
            self.result = {"type": "channel", "id": int(chat)}
            for alias, value in self.owner.items():
                if value == chat:
                    self.result["username"] = alias[1:]
        else:
            assert method == "getChatMember" and params["user_id"] == n
            self.result = {"user": user, "status": "left" if params["chat_id"] in self.left else "administrator",
                           "can_post_messages": (n, params["chat_id"]) not in self.readonly}

    def getresponse(self):
        payload = {"ok": self.code == 200, "error_code": self.code,
                   "result": self.result, "description": PRIVATE}
        return SimpleNamespace(status=self.code, read=lambda: json.dumps(payload).encode())

    def close(self):
        pass


class TelegramCLI(unittest.TestCase):
    def setUp(self):
        env_proxy = patch.dict(os.environ, {k: "" for k in (
            "HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "NO_PROXY", "no_proxy")})
        env_proxy.start()
        self.addCleanup(env_proxy.stop)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(temp.name)
        env = {"PATH": "/usr/bin:/bin", "HOME": temp.name, "GIT_CONFIG_GLOBAL": "/dev/null",
               "GIT_CONFIG_NOSYSTEM": "1"}
        subprocess.run(["/usr/bin/git", "init", "-q", "--template="], env=env, check=True)
        Path(".gitignore").write_text("/.local/\n")
        Path("hack/scripts").mkdir(parents=True)
        for script in ("tg-cli.py", "local_config.py", "http_transport.py"):
            shutil.copy(HACK / "scripts" / script, "hack/scripts")
        shutil.copytree(HACK / "templates/telegram", "hack/templates/telegram")
        self.tg = load_cli()
        self.fake = Services()
        https = patch.object(http.client, "HTTPSConnection", self.fake.connection)
        https.start()
        self.addCleanup(https.stop)
        self.tg.subprocess = SimpleNamespace(run=self.fake.security, PIPE=subprocess.PIPE,
                                             DEVNULL=subprocess.DEVNULL)
        ids = iter(uuid.UUID(int=i) for i in range(101, 200))
        self.tg.uuid = SimpleNamespace(uuid4=ids.__next__)

    def write(self, cfg):
        BASE.mkdir(parents=True, exist_ok=True)
        MANIFEST.write_text(json.dumps(cfg))
        MANIFEST.chmod(0o600)

    def read(self):
        return json.loads(MANIFEST.read_text())

    def files(self):
        return {str(p.relative_to(RULES)): p.read_bytes() for p in RULES.rglob("*.md")}

    def invoke(self, *args, answers=(), rc=0, message="", unchanged=False):
        def state():
            return {str(p): (p.read_bytes(), p.stat().st_mtime_ns) for p in BASE.rglob("*")
                    if p.is_file() and not p.name.endswith(".lock")}

        before = state()
        keys = self.fake.keys.copy()
        self.fake.calls.clear()
        prompts = []
        replies = iter(answers)

        def ask(prompt):
            prompts.append(prompt)
            answer = next(replies, None)
            if answer is None:
                raise EOFError
            return answer() if callable(answer) else answer

        out, err = io.StringIO(), io.StringIO()
        with patch("builtins.input", ask), patch.object(sys.stdin, "isatty", return_value=True), \
                redirect_stdout(out), redirect_stderr(err):
            result = self.tg.main(args)
        text = out.getvalue() + err.getvalue() + "".join(prompts)
        self.assertNotIn(PRIVATE, text)
        self.assertEqual(result, rc, text)
        self.assertIn(message, text)
        after = state()
        if unchanged:
            self.assertEqual(before, after)
            self.assertEqual(keys, self.fake.keys)
        if os.environ.get("TG_TEST_TRACE"):
            hashes = {p: hashlib.sha256(data).hexdigest() for p, (data, _) in sorted(after.items())}
            print(json.dumps([self._testMethodName, args, result, out.getvalue(), err.getvalue(),
                              prompts, self.fake.calls, self.fake.keys, hashes], ensure_ascii=False))
        return text

    def test_series_and_duplicate(self):
        self.fake.tokens = ["33", "44", "33"]
        text = self.invoke("connect-bots", "@alpha", answers=["", "y", B, "", "да", ""],
                           rc=1, message="уже подключён")
        self.assertIn("[Y/n]", text)
        self.assertIn("44 по умолчанию? [y/N]", text)
        bots = self.read()["bots"]
        self.assertEqual([(b["bot_id"], b["default"], b["pending_channels"]) for b in bots],
                         [("33", True, ["@alpha"]), ("44", False, [B])])
        self.assertEqual(self.fake.calls[-1], ("delete", account(103)))
        self.assertNotIn(account(103), self.fake.keys)
        self.assertNotIn(PRIVATE, MANIFEST.read_text())
        self.assertFalse(RULES.exists())

    def test_connect_cancel_invalid_and_conflict(self):
        self.fake.tokens = ["33", "invalid", "44"]
        self.invoke("connect-bots", A, rc=1, message="прервана", unchanged=True)
        self.invoke("connect-bots", B, rc=1, message="формат", unchanged=True)
        keys = self.fake.keys.copy()
        self.invoke("connect-bots", A, answers=[lambda: self.write(config(bot("11"))) or "y"],
                    rc=1, message="изменились")
        self.assertEqual(self.fake.keys, keys)
        self.assertEqual(self.read(), config(bot("11")))

    def test_refused_add_and_multiple_defaults(self):
        self.fake.keys[account(101)] = "11"
        self.write(config(bot("11")))
        self.invoke("connect-bots", A, rc=1, message="Keychain", unchanged=True)
        self.assertEqual(self.fake.calls, [("add", account(101))])
        self.fake.tokens = ["33"]
        self.invoke("connect-bots", B, answers=["y", ""])
        self.assertEqual([b["default"] for b in self.read()["bots"]], [True, True])
        self.assertFalse(RULES.exists())

    def test_invalid_input_before_access(self):
        self.write(config(bot("11")))
        self.invoke("setup-bots", "", "@bad/name", rc=1, message="CHANNELS", unchanged=True)
        self.assertFalse(self.fake.calls)
        self.invoke("connect-bots", "-1997852516353", rc=1, message="CHANNELS", unchanged=True)
        self.assertFalse(self.fake.calls)
        self.invoke("setup-bot", rc=1, message="tg:bots:setup", unchanged=True)
        self.assertFalse(self.fake.calls)

    def test_status_all_filtered_and_no_fallback(self):
        self.write(config(bot("11"), bot("22"), pairs=[("11", A, "write"), ("22", B, "read")]))
        self.fake.fail_find.add(account(11))
        text = self.invoke("status", rc=1, message="Keychain", unchanged=True)
        self.assertIn(A + ": не проверено", text)
        self.assertIn(B + ": administrator", text)
        self.assertEqual([c[1] for c in self.fake.calls if c[0] == "find"], [account(11), account(22)])
        self.invoke("setup-bots", rc=1, message="Бот 11", unchanged=True)
        self.assertEqual(self.fake.calls, [("find", account(11))])
        self.fake.webhook = True
        self.invoke("status", "@BOT22", message="webhook", unchanged=True)
        self.assertEqual([c[0] for c in self.fake.calls],
                         ["find", "getMe", "getUpdates", "getWebhookInfo", "getChat", "getChatMember"])
        self.assertFalse((BASE / "manifest.json.lock").exists())

    def test_http_proxy_tunnels_every_bot_api_request(self):
        self.write(config(bot("11", queue=[A])))
        os.environ.update(HTTPS_PROXY="http://127.0.0.1:2080/", HTTP_PROXY="http://ignored.invalid")
        with patch.object(http.client, "HTTPSConnection", return_value=self.fake) as connect, \
                patch.object(self.fake, "set_tunnel", create=True) as tunnel:
            self.invoke("status", unchanged=True)
            self.assertEqual(connect.call_count, 4)
            self.assertEqual(tunnel.call_count, 4)
            for args, kwargs in connect.call_args_list:
                self.assertEqual(args, ("127.0.0.1", 2080))
                self.assertGreater(kwargs["timeout"], 0)
            for args, kwargs in tunnel.call_args_list:
                self.assertEqual((args, kwargs), (("api.telegram.org", 443), {}))

    def test_http_proxy_failure_does_not_dial_directly(self):
        self.write(config(bot("11", queue=[A])))
        with patch.object(http.client, "HTTPSConnection", side_effect=OSError(PRIVATE)) as connect:
            for value in ("http://user:" + PRIVATE + "@localhost", "http://localhost:bad",
                          "http://localhost:0", "socks5://localhost:1080", "http://localhost/path"):
                os.environ["HTTP_PROXY"] = value
                self.invoke("status", rc=1, message="HTTP_PROXY", unchanged=True)
            connect.assert_not_called()
            os.environ["HTTP_PROXY"] = "http://proxy.invalid"
            text = self.invoke("status", rc=1, message="HTTP_PROXY", unchanged=True)
            self.assertNotIn("proxy.invalid", text)
            connect.assert_called_once_with("proxy.invalid", 80, timeout=15)

    def test_status_continues_after_tls_initialization_failure(self):
        self.write(config(bot("11"), bot("22"), pairs=[("11", A, "read"), ("22", B, "read")]))
        connect = http.client.HTTPSConnection
        attempts = []

        def unavailable_once(*args, **kwargs):
            if not attempts:
                attempts.append(True)
                raise OSError(PRIVATE)
            return connect(*args, **kwargs)

        http.client.HTTPSConnection = unavailable_once
        text = self.invoke("status", rc=1, message=A + ": не проверено", unchanged=True)
        self.assertIn(B + ": administrator", text)

    def test_selection_rename(self):
        self.write(config(bot("11", False, [A])))
        self.invoke("setup-bots", rc=1, message="TGBOT", unchanged=True)
        self.assertFalse(self.fake.calls)
        self.fake.names["11"] = "renamed"
        self.invoke("status", "@bot11", rc=1, message="getMe", unchanged=True)
        self.invoke("status", "11", unchanged=True)
        self.fake.keys[account(11)] = "22"
        self.invoke("setup-bots", "11", rc=1, message="getMe", unchanged=True)
        self.fake.keys[account(11)] = "11"
        self.invoke("setup-bots", "11", answers=["read", "y"])
        self.assertEqual(self.read()["bots"][0]["username"], "renamed")
        self.write(config(bot("11"), dict(bot("22"), username="BOT11")))
        for selector in ("@bot11", "33", "@unknown"):
            self.invoke("status", selector, rc=1, message="TGBOT", unchanged=True)
            self.assertFalse(self.fake.calls)

    def test_many_to_many_and_discovery(self):
        cfg = config(bot("11", True, ["@alpha"]), bot("22"))
        self.write(cfg)
        self.fake.events = [{"my_chat_member": {"chat": {"id": int(B), "type": "channel"},
                                                 "new_chat_member": {"user": {"id": 11}}}}]
        self.invoke("setup-bots", "", A + "," + C, answers=["WRITE", "read", "skip", "да"])
        self.assertEqual(len([c for c in self.fake.calls if c[0] == "getChatMember"]), 3)
        first = self.read()
        self.assertEqual(first["bots"][0]["pending_channels"], [C])
        self.assertEqual(first["context"], cfg["context"])
        self.assertEqual(first["bots"][0]["credentials"], cfg["bots"][0]["credentials"])
        self.assertEqual(first["bots"][1], cfg["bots"][1])
        self.assertEqual(set(self.files()), paths("11", A) | paths("11", B))
        shared = RULES / f"channels/{A}/instructions.md"
        shared.write_text("Авторский текст")
        self.invoke("setup-bots", "22", A + ",@beta", answers=["read", "write", "y"])
        self.assertEqual(shared.read_text(), "Авторский текст")
        self.assertEqual(set(self.files()), paths("11", A) | paths("11", B) | paths("22", A) | paths("22", B))
        self.assertEqual(self.read()["bindings"], config(pairs=[
            ("11", A, "write"), ("11", B, "read"), ("22", A, "read"), ("22", B, "write")
        ])["bindings"])

    def test_skip_by_name_then_assign(self):
        self.write(config(bot("11", queue=["@ALPHA"])))
        self.invoke("setup-bots", answers=["skip", "y"])
        self.assertFalse(self.read()["bindings"])
        self.assertEqual(self.read()["bots"][0]["pending_channels"], [A])
        self.assertFalse(RULES.exists())
        self.fake.owner["@alpha"] = B
        self.invoke("setup-bots", answers=["read", "y"])
        self.assertEqual(self.read()["bots"][0]["pending_channels"], [])
        self.assertEqual(self.read()["bindings"][0]["chat_id"], A)
        self.assertNotIn("@ALPHA", str(self.fake.calls))

    def test_revoked(self):
        self.write(config(bot("11"), pairs=[("11", A, "write")]))
        self.fake.readonly.add(("11", A))
        self.invoke("status", rc=1, message="недоступен", unchanged=True)
        for answer in ("write", "", "cancel"):
            self.invoke("setup-bots", answers=[answer], rc=1, message="отозвано", unchanged=True)
        self.invoke("setup-bots", answers=["read", "y"])
        self.assertEqual(self.read()["bindings"][0]["mode"], "read")

    def test_partial_and_total_failure(self):
        self.write(config(bot("11", queue=["@unknown"]), pairs=[("11", A, "read"), ("11", B, "write")]))
        self.fake.unavailable.update([A, B])
        self.invoke("setup-bots", rc=1, message="Нет проверенных", unchanged=True)
        self.fake.unavailable.remove(A)
        self.invoke("setup-bots", answers=["", ""], rc=1, message="частичный", unchanged=True)
        self.invoke("setup-bots", "", C, answers=["", "skip", "y"], rc=1, message=B + ": не проверено")
        self.assertEqual(set(self.files()), paths("11", A))
        self.assertEqual(self.read()["bots"][0]["pending_channels"], ["@unknown", C])
        self.assertEqual(self.read()["bindings"][1]["mode"], "write")
        self.assertEqual(self.read()["channels"][B], {"username": "former"})

    def test_membership_failure_pins_id_and_discovery_failure(self):
        self.fake.left.add(B)
        self.fake.events = None
        self.write(config(bot("11", queue=["@beta", B, "@alpha"])))
        self.invoke("status", rc=1, message="события", unchanged=True)
        self.invoke("setup-bots", answers=["read", "да"], rc=1, message="события", unchanged=True)
        self.fake.events = []
        self.invoke("setup-bots", answers=["read", "да"], rc=1, message="членство")
        self.assertEqual(self.read()["bots"][0]["pending_channels"], [B])
        self.assertEqual(set(self.files()), paths("11", A))

    def test_post_commit_retry(self):
        self.write(config(bot("11", queue=[A])))
        template = Path("hack/templates/telegram/bot-channel-instructions.md")
        data = template.read_bytes()
        template.unlink()
        self.invoke("setup-bots", answers=["write", "y"], rc=1,
                    message=f"bots/11/channels/{A}/instructions.md")
        self.assertEqual(self.read()["bindings"][0]["mode"], "write")
        self.assertEqual(len(self.files()), 2)
        template.write_bytes(data)
        self.invoke("setup-bots", answers=["", "n"], rc=1, unchanged=True)
        self.invoke("setup-bots", answers=["", "y"])
        self.assertIn("getChatMember", [c[0] for c in self.fake.calls])
        self.assertEqual(set(self.files()), paths("11", A))

    def test_existing_instructions_do_not_require_templates(self):
        self.write(config(bot("11"), pairs=[("11", A, "read")]))
        for name in paths("11", A):
            path = RULES / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("Авторские правила")
        shutil.rmtree("hack/templates/telegram")
        before = self.files()
        self.invoke("setup-bots", answers=["", "да"])
        self.assertEqual(self.files(), before)

    def test_lock_snapshot_and_paths(self):
        self.write(config(bot("11", queue=[A])))
        with self.tg.Store("telegram").locked():
            self.invoke("setup-bots", answers=["read", "y"], rc=1, unchanged=True)
        changed = config(bot("22"))
        self.invoke("setup-bots", answers=["read", lambda: self.write(changed) or "y"],
                    rc=1, message="изменились")
        self.assertEqual(self.read(), changed)
        self.assertFalse(RULES.exists())
        self.write(config(bot("11", queue=[A])))
        RULES.symlink_to(Path("hack").resolve(), target_is_directory=True)
        self.invoke("setup-bots", answers=["read", "y"], rc=1, unchanged=True)
        self.assertFalse(Path("hack/bots").exists())

    def test_bad_manifest(self):
        cfg = config(bot("11"), pairs=[("11", A, "read")])
        for bad in [dict(cfg, schema_version=v) for v in (1, True, 2.0, "2")] + [
                dict(cfg, bots=[bot("11"), bot("11")]), dict(cfg, context=[]),
                dict(cfg, bindings=cfg["bindings"] * 2), dict(cfg, channels={}),
                dict(cfg, unknown=PRIVATE), config(bot("11"), pairs=[("22", A, "read")]),
                config(bot("11"), pairs=[("11", A, "admin")])]:
            self.write(bad)
            self.invoke("status", rc=1, message="схему", unchanged=True)
            self.assertFalse(self.fake.calls)
        for path, value in [
                (("bot_id",), 11), (("bot_id",), "011"), (("bot_id",), "1099511627776"),
                (("default",), 1), (("pending_channels",), ["-1000000000000"]),
                (("credentials", "provider"), "inactive"), (("credentials", "macos_keychain"), None),
                (("credentials", "macos_keychain", "service"), PRIVATE),
                (("credentials", "macos_keychain", "account"), "other")]:
            bad = deepcopy(cfg)
            parent = bad["bots"][0]
            for part in path[:-1]:
                parent = parent[part]
            parent[path[-1]] = value
            self.write(bad)
            self.invoke("connect-bots", A, rc=1, message="схему", unchanged=True)
            self.assertFalse(self.fake.calls)
        MANIFEST.write_text('{"bots":[],"bots":[]}')
        self.invoke("setup-bots", rc=1, message="JSON", unchanged=True)
        self.assertFalse(self.fake.calls)

    def test_rules_without_services(self):
        tg = self.tg
        self.assertEqual(tg.select([bot("11"), bot("22")], "")["bot_id"], "11")
        self.assertEqual(tg.select([bot("11"), bot("22")], "@BOT22")["bot_id"], "22")
        chat = {"type": "channel", "id": int(A), "active_usernames": ["Alias"]}
        self.assertEqual(tg.resolve(chat, "@alias"), A)
        for invalid in (dict(chat, type="group"), dict(chat, id=int(B)), dict(chat, id=A)):
            with self.assertRaises(tg.Failure):
                tg.resolve(invalid, A)
        member = {"user": {"id": 11, "is_bot": True}, "status": "member", "can_post_messages": True}
        self.assertEqual(tg.modes(member, "11"), ("read",))
        with self.assertRaises(tg.Failure):
            tg.modes(member, "22")
        with self.assertRaises(tg.Failure):
            tg.modes(dict(member, status="left"), "11")
        self.assertEqual(tg.modes(dict(member, status="administrator"), "11"), ("read", "write"))
        verified = {A: tg.Channel("alpha", "member", ("read",), "write"),
                    C: tg.Channel(None, "member", ("read",), None)}
        cfg = config(bot("11"), bot("22"), pairs=[("11", A, "write"), ("11", B, "read"), ("22", A, "write")])
        before = deepcopy(cfg)
        report = tg.Report("new", tg.current_modes(cfg, "11"), verified, {B: "error", "@other": "error"})
        for invalid in ("", "skip", "write"):
            with self.assertRaises(tg.Failure):
                verified[A].choose(invalid)
        choices = {A: verified[A].choose("read"), C: verified[C].choose("skip")}
        updated, files, name = tg.plan(cfg, cfg["bots"][0], "11", report, choices)
        self.assertEqual(cfg, before)
        self.assertEqual(name, "new")
        self.assertEqual(updated["bots"][0]["pending_channels"], ["@other", C])
        self.assertEqual(updated["bindings"][0]["mode"], "read")
        self.assertEqual(updated["bindings"][1:], before["bindings"][1:])
        self.assertEqual(set(files), paths("11", A))
        self.assertFalse(self.fake.calls)


if __name__ == "__main__":
    unittest.main()
