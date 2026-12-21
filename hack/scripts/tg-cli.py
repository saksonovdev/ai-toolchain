"""Локальные привязки Telegram. Запускать через task tg:* из корня Git."""

from contextlib import contextmanager
from dataclasses import dataclass
from http.client import HTTPException
import json
from pathlib import Path
import re
import signal
import subprocess
import sys
from urllib.parse import urlencode
import uuid

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
from local_config import Failure, Store
from http_transport import connection

SERVICE = "ai-toolchain.telegram"
API_HOST = "api.telegram.org"
PROVIDER = "macos_keychain"
TEMPLATES = SCRIPTS.parent / "templates" / "telegram"


def username(value):
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_]{1,32}", value)


def channel_id(value):
    # https://core.telegram.org/api/bots/ids#supergroup-channel-ids
    return (isinstance(value, str) and re.fullmatch(r"-[1-9][0-9]{12}", value)
            and -1997852516352 <= int(value) <= -1000000000001)


def bot_id(value):
    return (isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{0,12}", value)
            and int(value) <= 1099511627775)


def target(value):
    return channel_id(value) or (isinstance(value, str) and value.startswith("@")
                                 and username(value[1:]))


def require(condition):
    if not condition:
        raise Failure("Некорректная конфигурация Telegram. Проверьте схему v2 и связи ID.")


def fields(obj, required, optional=()):
    require(isinstance(obj, dict) and set(required) <= obj.keys() <= set(required).union(optional))
    if "username" in obj:
        require(username(obj["username"]))


def validate(cfg):
    fields(cfg, ("schema_version", "bots", "channels", "bindings"), ("context",))
    require(type(cfg["schema_version"]) is int and cfg["schema_version"] == 2)
    require(isinstance(cfg.get("context", {}), dict))
    require(isinstance(cfg["bots"], list) and cfg["bots"])
    ids = set()
    for bot in cfg["bots"]:
        fields(bot, ("bot_id", "default", "pending_channels", "credentials"), ("username",))
        require(bot_id(bot["bot_id"]) and bot["bot_id"] not in ids)
        ids.add(bot["bot_id"])
        require(type(bot["default"]) is bool)
        require(isinstance(bot["pending_channels"], list) and all(map(target, bot["pending_channels"])))
        cred = bot["credentials"]
        require(isinstance(cred, dict) and cred.get("provider") == PROVIDER)
        require(all(isinstance(v, dict) for k, v in cred.items() if k != "provider"))
        key = cred.get(PROVIDER)
        fields(key, ("service", "account"))
        require(key["service"] == SERVICE and isinstance(key["account"], str)
                and re.fullmatch(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", key["account"]))
    require(isinstance(cfg["channels"], dict))
    for chat, info in cfg["channels"].items():
        require(channel_id(chat))
        fields(info, (), ("username",))
    require(isinstance(cfg["bindings"], list))
    pairs = set()
    for binding in cfg["bindings"]:
        fields(binding, ("bot_id", "chat_id", "mode"))
        pair = binding["bot_id"], binding["chat_id"]
        require(bot_id(pair[0]) and pair[0] in ids and channel_id(pair[1])
                and pair[1] in cfg["channels"] and pair not in pairs)
        require(binding["mode"] in ("read", "write"))
        pairs.add(pair)


def select(bots, selector):
    if not selector:
        for bot in bots:
            if bot["default"]:
                return bot
        raise Failure("Нет бота по умолчанию. Задайте TGBOT.")
    matches = [b for b in bots if b["bot_id"] == selector or
               (selector.startswith("@") and username(selector[1:])
                and b.get("username", "").lower() == selector[1:].lower())]
    if len(matches) != 1:
        raise Failure("Нет единственного совпадения TGBOT. Укажите ID подключённого бота.")
    return matches[0]


def channels(text):
    items = text.split(",") if text else []
    if not all(map(target, items)):
        raise Failure("Укажите CHANNELS через запятую: @имя или отрицательный ID канала.")
    return list(dict.fromkeys(items))


def keychain(action, account):
    args = ["/usr/bin/security", action + "-generic-password", "-s", SERVICE, "-a", account]
    # Флаг -w без значения: ввод через скрытое приглашение самой security.
    if action != "delete":
        args.append("-w")
    try:
        result = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except OSError:
        raise Failure("Не удалось запустить security. Проверьте доступ к macOS Keychain.") from None
    if result.returncode:
        raise Failure("Операция Keychain не выполнена. Проверьте доступ к связке ключей.")
    return result.stdout.rstrip(b"\n")


@contextmanager
def defer_cancel():
    # Дождаться кода security, чтобы отличить новую запись от чужой при отказе.
    cancelled = []
    handlers = {sig: signal.signal(sig, lambda *_: cancelled.append(True))
                for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        yield
    finally:
        for sig, handler in handlers.items():
            signal.signal(sig, handler)
    if cancelled:
        raise KeyboardInterrupt


class WebhookConflict(Failure):
    pass


class Telegram:
    def __init__(self, account):
        raw = keychain("find", account)
        if not re.fullmatch(rb"[0-9]+:[A-Za-z0-9_-]+", raw):
            raise Failure("Проверьте формат токена в Keychain.")
        self._token = raw.decode("ascii")

    def request(self, method, **params):
        # Не передаём URL в argv и не переходим по перенаправлениям.
        try:
            with connection(API_HOST) as conn:
                path = f"/bot{self._token}/{method}"
                conn.request("GET", path + ("?" + urlencode(params) if params else ""))
                response = conn.getresponse()
                data = json.loads(response.read())
            if isinstance(data, dict):
                if (method == "getUpdates" and response.status == 409
                        and data.get("ok") is False and data.get("error_code") == 409):
                    raise WebhookConflict("Конфликт getUpdates. Проверьте webhook.")
                if response.status == 200 and data.get("ok") is True and "result" in data:
                    return data["result"]
        except (OSError, HTTPException, ValueError, RecursionError):
            pass
        raise Failure(f"Ошибка Telegram {method}. Проверьте подключение и права бота.")

    def discover(self, number):
        try:
            events = self.request("getUpdates", limit=100, timeout=0)
        except WebhookConflict:
            info = self.request("getWebhookInfo")
            if isinstance(info, dict) and isinstance(info.get("url"), str) and info["url"]:
                return None
            raise
        if not isinstance(events, list):
            raise Failure("Проверьте ответ getUpdates.")
        found = []
        for event in events:
            update = obj(obj(event).get("my_chat_member"))
            chat = obj(update.get("chat"))
            user = obj(obj(update.get("new_chat_member")).get("user"))
            if (chat.get("type") == "channel" and str(user.get("id")) == number
                    and type(chat.get("id")) is int and channel_id(str(chat["id"]))):
                found.append(str(chat["id"]))
        return found


def obj(value):
    return value if isinstance(value, dict) else {}


def identity(me, expected=None, selector=""):
    me = obj(me)
    number = str(me.get("id"))
    if (me.get("is_bot") is not True or type(me.get("id")) is not int or not bot_id(number)
            or ("username" in me and not username(me["username"]))
            or (expected and expected != number)
            or (selector.startswith("@") and me.get("username", "").lower() != selector[1:].lower())):
        raise Failure("getMe не подтвердил бота. Проверьте ID, имя и запись Keychain.")
    return number, me.get("username")


def resolve(chat, address):
    number = str(chat.get("id"))
    if (chat.get("type") != "channel" or type(chat.get("id")) is not int or not channel_id(number)
            or ("username" in chat and not username(chat["username"]))):
        raise Failure("Telegram не подтвердил канал.")
    aliases = chat.get("active_usernames", [])
    names = [chat.get("username")] + (aliases if isinstance(aliases, list) else [])
    if number != address and not any(username(s) and "@" + s.lower() == address.lower() for s in names):
        raise Failure("Telegram не подтвердил адрес канала.")
    return number


def modes(member, number):
    user = obj(member.get("user"))
    status = member.get("status")
    if (user.get("is_bot") is not True or type(user.get("id")) is not int
            or str(user["id"]) != number or status not in ("creator", "administrator", "member")):
        raise Failure("Не подтверждено членство бота.")
    if status == "administrator" and member.get("can_post_messages") is True:
        return ("read", "write")
    return ("read",)


@dataclass
class Channel:
    name: str
    status: str
    allowed: tuple
    current: str

    @property
    def revoked(self):
        return self.current is not None and self.current not in self.allowed

    @property
    def options(self):
        return self.allowed if self.current else (*self.allowed, "skip")

    def choose(self, answer):
        mode = answer.strip().lower() or self.current
        if mode not in self.options:
            raise Failure("Настройка отменена. Выберите доступный режим при повторном запуске.")
        return mode


@dataclass
class Report:
    name: str
    current: dict
    verified: dict
    failed: dict
    incomplete: bool = False
    webhook: bool = False

    @property
    def partial(self):
        return bool(self.failed or self.incomplete)


def current_modes(cfg, number):
    return {b["chat_id"]: b["mode"] for b in cfg["bindings"] if b["bot_id"] == number}


def inspect_channels(current, bot, selector, extra):
    number = bot["bot_id"]
    api = Telegram(bot["credentials"][PROVIDER]["account"])
    _, name = identity(api.request("getMe"), number, selector)
    report = Report(name, current, {}, {})
    try:
        discovered = api.discover(number)
        report.webhook = discovered is None
    except Failure:
        discovered = []
        report.incomplete = True
    addresses = [*current, *bot["pending_channels"], *(discovered or []), *extra]
    for address in dict.fromkeys(addresses):
        chat_id = address
        try:
            chat = obj(api.request("getChat", chat_id=address))
            chat_id = resolve(chat, address)
            if chat_id in report.verified or chat_id in report.failed:
                continue
            member = obj(api.request("getChatMember", chat_id=chat_id, user_id=number))
            report.verified[chat_id] = Channel(chat.get("username"), member.get("status"),
                                               modes(member, number), current.get(chat_id))
        except Failure as error:
            report.failed[chat_id] = str(error)
    return report


def plan(cfg, bot, selector, report, choices):
    """Не меняем исходный снимок. Порядок существующих пар сохраняется."""
    number = bot["bot_id"]
    queue = [addr for addr in report.failed if addr not in report.current]
    selected = dict(bot, pending_channels=queue)
    if selector == number:
        if report.name:
            selected["username"] = report.name
        else:
            selected.pop("username", None)
    bots = [selected if b["bot_id"] == number else b for b in cfg["bots"]]
    bindings = {(b["bot_id"], b["chat_id"]): b for b in cfg["bindings"]}
    catalog = cfg["channels"].copy()
    paths = {}
    for chat, mode in choices.items():
        if mode == "skip":
            queue.append(chat)
            continue
        name = report.verified[chat].name
        catalog[chat] = {"username": name} if name else {}
        bindings[number, chat] = {"bot_id": number, "chat_id": chat, "mode": mode}
        paths[f"bots/{number}/instructions.md"] = "bot"
        paths[f"channels/{chat}/instructions.md"] = "channel"
        paths[f"bots/{number}/channels/{chat}/instructions.md"] = "bot-channel"
    updated = dict(cfg, bots=bots, channels=catalog, bindings=list(bindings.values()))
    return updated, paths, selected.get("username")


def save_setup(store, cfg, previous, paths):
    validate(cfg)
    with store.locked() as lock:
        needed = [path for path in paths if not store.check_instruction(path)]
        with store.stage(cfg, previous, lock) as pending:
            pending.install()
        missing = []
        for path in needed:
            try:
                data = (TEMPLATES / f"{paths[path]}-instructions.md").read_bytes()
                store.create_instruction(path, data)
            except (Failure, OSError):
                missing.append(path)
        return missing


def yes(prompt, default=False):
    answer = input(prompt + (" [Y/n] " if default else " [y/N] ")).strip().lower()
    if answer in ("y", "да"):
        return True
    if answer in ("n", "нет"):
        return False
    if not answer:
        return default
    raise Failure("Ответьте «да» или «нет». Операция отменена.")


def connect_one(store, initial):
    cfg, previous = store.snapshot()
    if cfg is None:
        cfg = {"schema_version": 2, "bots": [], "channels": {}, "bindings": []}
    else:
        validate(cfg)
    queue = initial or channels(input("Каналы через запятую (Enter — без каналов): "))
    account = str(uuid.uuid4())
    pending = None
    added = False
    print("Введите токен в скрытом приглашении Keychain.", file=sys.stderr, flush=True)
    try:
        with defer_cancel():
            keychain("add", account)
            added = True
        number, name = identity(Telegram(account).request("getMe"))
        if any(b["bot_id"] == number for b in cfg["bots"]):
            raise Failure("Этот бот уже подключён. Используйте tg:bots:setup.")
        default = yes(f"Выбирать бота {number} по умолчанию?", not cfg["bots"])
        credentials = {"provider": PROVIDER, PROVIDER: {"service": SERVICE, "account": account}}
        bot = dict(bot_id=number, pending_channels=queue, default=default, credentials=credentials)
        if name:
            bot["username"] = name
        cfg["bots"].append(bot)
        validate(cfg)
        with store.locked() as lock, store.stage(cfg, previous, lock) as pending:
            pending.install()
        return number
    finally:
        if added and (pending is None or not pending.installed):
            try:
                with defer_cancel():
                    keychain("delete", account)
            except Failure:
                print(f"Удалите пробную запись Keychain {SERVICE} / {account}.", file=sys.stderr)


def connect(store, initial):
    while True:
        number = connect_one(store, initial)
        print(f"Бот {number} подключён.")
        if not yes("Подключить ещё одного бота?"):
            return 0
        initial = []


def check(bot, current, selector, extra=()):
    print(f"Бот {bot['bot_id']}:", flush=True)
    report = inspect_channels(current, bot, selector, extra)
    if report.webhook:
        print("Активен webhook, события недоступны.", file=sys.stderr)
    if report.incomplete:
        print("Не удалось получить события членства.", file=sys.stderr)
    if not report.verified and not report.failed:
        raise Failure("Нет известных каналов. Задайте CHANNELS при настройке.")
    for chat, info in report.verified.items():
        label = " @" + info.name if info.name else ""
        print(f"{chat}: {info.status}{label}; доступны {', '.join(info.allowed)}; "
              f"режим: {info.current or 'нет'}")
    for addr, error in report.failed.items():
        print(f"{addr}: не проверено. {error}", file=sys.stderr)
    return report


def status(cfg, selector):
    bots = [select(cfg["bots"], selector)] if selector else cfg["bots"]
    failed = False
    print("Проверка известных каналов. Список может быть неполным.")
    for bot in bots:
        current = current_modes(cfg, bot["bot_id"])
        try:
            report = check(bot, current, selector)
        except Failure as error:
            print(f"Бот {bot['bot_id']}: {error}", file=sys.stderr)
            for addr in (*current, *bot["pending_channels"]):
                print(f"{addr}: не проверено.", file=sys.stderr)
            failed = True
            continue
        failed |= report.partial
        for chat, info in report.verified.items():
            if info.revoked:
                print(f"{chat}: режим недоступен. Повторите настройку.", file=sys.stderr)
                failed = True
    return int(failed)


def choose_mode(chat, info):
    if info.revoked:
        print("Право публикации отозвано. Выберите read или отмените настройку.")
    hint = f" [Enter: {info.current}]" if info.current and not info.revoked else ""
    return info.choose(input(f"{chat}: {'/'.join(info.options)}/cancel{hint} "))


def setup(store, cfg, previous, selector, extra):
    bot = select(cfg["bots"], selector)
    number = bot["bot_id"]
    report = check(bot, current_modes(cfg, number), selector, extra)
    if report.incomplete:
        raise Failure("Не удалось проверить список каналов. Настройки не записаны.")
    if not report.verified:
        raise Failure("Нет проверенных каналов. Проверьте права бота.")
    choices = {chat: choose_mode(chat, info) for chat, info in report.verified.items()}
    updated, paths, name = plan(cfg, bot, selector, report, choices)
    print(f"Итог для бота {number}:")
    if name != bot.get("username"):
        print("Новое имя бота:", name or "нет")
    for chat, mode in choices.items():
        print(f"{chat}: {mode}")
    for addr in report.failed:
        print(f"{addr}: не проверено, разрешение не подтверждено.")
    if not yes("Сохранить частичный результат?" if report.partial else "Сохранить настройки?"):
        raise Failure("Настройка отменена.")
    missing = save_setup(store, updated, previous, paths)
    print("Настройки сохранены.")
    if missing:
        raise Failure("Не созданы инструкции: " + ", ".join(missing) + ". Повторите настройку.")
    return int(report.partial)


def run(command, selector="", extra=""):
    store = Store("telegram")
    if command in ("connect-bots", "setup-bots") and not sys.stdin.isatty():
        raise Failure("Запустите команду в своём терминале.")
    if command == "connect-bots":
        return connect(store, channels(selector))
    if command not in ("status", "setup-bots"):
        raise Failure("Используйте tg:bots:connect, tg:bots:status или tg:bots:setup.")
    cfg, previous = store.snapshot()
    if cfg is None:
        raise Failure("Сначала подключите бота: task tg:bots:connect.")
    validate(cfg)
    if command == "status":
        return status(cfg, selector)
    return setup(store, cfg, previous, selector, channels(extra))


def main(args):
    try:
        if not args or len(args) > (3 if args[0] == "setup-bots" else 2):
            raise Failure("Проверьте параметры команды tg.")
        return run(*args)
    except Failure as error:
        print(error, file=sys.stderr)
    except (EOFError, KeyboardInterrupt):
        print("Операция прервана.", file=sys.stderr)
    except (OSError, UnicodeError):
        print("Ошибка ввода или записи. Проверьте терминал и локальные файлы.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    sys.exit(main(sys.argv[1:]))
