"""Локальная доска владельца. GitHub Apps используются только для чтения."""

import ctypes
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[2]
BOARD = ROOT.with_name(ROOT.name + "-backlog")
REF = "refs/heads/backlog"
EMPTY = "0" * 40
INDEX = "backlog/issues.json"
GUARD = ROOT / "hack/scripts/backlog-pre-push.sh"
CONFIG = "backlog/config.yml"
SETTINGS = """project_name: "Planning"
backlog_data_version: "v2.0.2"
default_status: "To Do"
statuses: ["To Do", "In Progress", "Done"]
labels: []
date_format: "yyyy-mm-dd"
auto_open_browser: false
browser_hostname: "127.0.0.1"
remote_operations: false
auto_commit: false
filesystem_only: true
bypass_git_hooks: false
check_active_branches: false
task_prefix: "task"
"""
VIEWS = {
    "board": ["board"],
    "browser": ["browser", "--host", "127.0.0.1", "--no-open"],
    "list": ["task", "list", "--plain", "--max-count", "10000"],
    "ready": ["task", "list", "--ready", "--plain", "--max-count", "10000"],
    "flow": ["task", "flow", "--plain"],
}


def require(ok, message="Конфликт. Проверьте ветку, вершину и содержимое доски."):
    if not ok:
        raise ValueError(message)


def run(*args, cwd=None, data=None):
    return subprocess.run(args, cwd=cwd or BOARD, input=data, text=True, check=True,
                          stdout=subprocess.PIPE).stdout


def git(*args, cwd=None):
    return run("git", *args, cwd=cwd).strip()


def origin():
    url = git("remote", "get-url", "--all", "origin", cwd=ROOT)
    require(re.fullmatch(r"https://github\.com/[\w.-]+/[\w.-]+\.git", url))
    return url


def remote():
    lines = git("ls-remote", "--refs", "origin", REF)
    if not lines:
        return EMPTY
    require(re.fullmatch("[0-9a-f]{40}\t" + REF, lines))
    return lines[:40]


def head():
    require(git("symbolic-ref", "HEAD") == REF)
    tip = git("for-each-ref", "--format=%(objectname)", REF)
    require(not tip or re.fullmatch("[0-9a-f]{40}", tip))
    return tip or EMPTY


def init():
    url = origin()
    BOARD.mkdir(mode=0o700)
    git("init", "-b", "backlog")
    hook = BOARD / ".git/hooks/pre-push"
    hook.parent.mkdir(exist_ok=True)
    with hook.open("xb") as file:
        file.write(GUARD.read_bytes())
    hook.chmod(0o700)
    git("remote", "add", "-t", "backlog", "origin", url)
    tip = remote()
    if tip == EMPTY:
        (BOARD / "backlog").mkdir()
        (BOARD / CONFIG).write_text(SETTINGS)
        (BOARD / INDEX).write_text("{}\n")
    else:
        git("fetch", "--no-tags", "origin", REF)
        require(git("rev-parse", "FETCH_HEAD") == tip)
        history(tip)
        git("checkout", "-b", "backlog", tip)
    print(BOARD)


def files(directory=None):
    directory = directory or BOARD
    result = {}
    def fail(error):
        raise error

    for root, dirs, names in os.walk(directory, onerror=fail):
        if Path(root) == BOARD:
            dirs.remove(".git")
        require(all(not (Path(root) / d).is_symlink() for d in dirs))
        for filename in names:
            path = Path(root) / filename
            name = path.relative_to(directory).as_posix()
            require(not path.is_symlink() and path.is_file() and path.stat().st_nlink == 1
                    and not os.access(path, os.X_OK))
            require(allowed_file(name), "Посторонний файл. Проверьте состав дерева плана.")
            result[name] = path.read_bytes().decode()
    require(result.get(CONFIG) == SETTINGS and INDEX in result)
    return result


def allowed_file(name):
    return name in (CONFIG, INDEX) or re.fullmatch(
        r"backlog/(tasks/task-|milestones/m-)[0-9]+(?: - [^/\r\n]+)?\.md", name)


def scan(state):
    with tempfile.TemporaryDirectory() as tmp:
        for name, value in state.items():
            path = Path(tmp) / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(value)
        run("gitleaks", "dir", "--config", ROOT / ".gitleaks.toml", "--redact=100",
            "--no-banner", "--ignore-gitleaks-allow", "--log-level", "error", tmp, cwd=ROOT)


def history(tip):
    # Проверяем также промежуточные коммиты до отправки и до checkout.
    for line in git("rev-list", "--parents", tip).splitlines():
        require(len(line.split()) <= 2)
        sha = line.split()[0]
        paths = git("ls-tree", "-r", "-z", sha).split("\0")
        for entry in paths[:-1]:
            mode, path = entry.split("\t", 1)
            require(mode.startswith("100644 blob ") and allowed_file(path))
        require(run("git", "show", f"{sha}:{CONFIG}") == SETTINGS)
        git("cat-file", "-e", f"{sha}:{INDEX}")
    run("gitleaks", "git", "--config", ROOT / ".gitleaks.toml", "--redact=100",
        "--no-banner", "--ignore-gitleaks-allow", "--log-level", "error",
        f"--log-opts=--root {tip} --", ".")


def block(key, item):
    return "\n".join(["<!-- SECTION:DESCRIPTION:BEGIN -->",
                      f"GitHub #{key} ({item['state']}): {item['url']}",
                      *item["specs"], "<!-- SECTION:DESCRIPTION:END -->"])


READ_METADATA = """
def metadata(raw)
  stream = YAML.parse_stream(raw)
  raise unless stream.children.size == 1 && stream.children.first.root.mapping?
  stream.each do |node|
    next unless node.mapping?
    keys = node.children.each_slice(2).map do |key, _|
      raise unless key.scalar? && key.value != "<<"
      key.value
    end
    raise unless keys.uniq == keys
  end
  YAML.safe_load(raw)
end
begin
  puts JSON.generate(JSON.parse(STDIN.read).transform_values { |v| metadata(v) })
rescue StandardError
  exit 1
end
"""


def cards(state, records, *, allow_missing=False):
    # Используем системный Psych в безопасном режиме без объектов и алиасов.
    parts = {}
    for name, content in state.items():
        if name.startswith("backlog/tasks/"):
            start, meta, body = re.split(r"^---\n", content, maxsplit=2, flags=re.M)
            require(not start)
            parts[name] = (meta, body)
    raw = json.dumps({k: v[0] for k, v in parts.items()})
    # После safe_load дубликаты ключей уже не видны: последнее значение
    # может скрыть зависимость. Проверяем дерево до сборки словаря.
    try:
        parsed = json.loads(run("ruby", "-rjson", "-ryaml", "-e", READ_METADATA, data=raw, cwd=ROOT))
    except subprocess.CalledProcessError:
        raise ValueError("Проверьте YAML карточек: нужен один документ без повторных ключей и слияний.") from None
    result = {}
    for path, meta in parsed.items():
        key = re.fullmatch(r"backlog/tasks/task-(\d+)(?: - [^/]+)?\.md", path)[1]
        require(key in records and key not in result and meta["id"] == "TASK-" + key)
        item = records[key]
        body = parts[path][1]
        require(meta["title"] == item["title"] and block(key, item) in body
                and body.count("<!-- SECTION:DESCRIPTION:BEGIN -->") == 1,
                f"Конфликт #{key}. Сверьте заголовок и описание с реестром.")
        result[key] = (path, meta, body)
    require(allow_missing or result.keys() == records.keys(), "Проверьте реестр и отсутствующие карточки.")
    return result


def read_issues(known):
    request = {"repo": origin()[len("https://github.com/"):-4],
               "known": {k: v["id"] for k, v in known.items()}}
    data = json.loads(run("/bin/sh", ROOT / "hack/scripts/gh-cli.sh", "backlog-issues",
                          data=json.dumps(request), cwd=ROOT))
    require(isinstance(data, dict) and known.keys() <= data.keys()
            and len({item["id"] for item in data.values()}) == len(data))
    for key, item in data.items():
        require(item.keys() == {"id", "title", "state", "url", "specs"}
                and item["url"] == f"https://github.com/{request['repo']}/issues/{key}")
    return data


def render(meta, body):
    require(all(re.fullmatch(r"[a-zA-Z_][\w-]*", k) for k in meta))
    fields = "".join(f"{key}: {json.dumps(value, ensure_ascii=False)}\n" for key, value in meta.items())
    return f"---\n{fields}---\n{body}"


def plan(state, known, existing, incoming):
    updated = state.copy()
    for key, item in incoming.items():
        require(re.fullmatch("[1-9][0-9]*", key) and item["state"] in ("open", "closed"))
        if key in existing:
            old = known[key]
            require(old["id"] == item["id"])
            if old == item:
                continue
            path, meta, body = existing[key]
            meta = meta.copy()
            body = body.replace(block(key, old), block(key, item), 1)
            if old["state"] != item["state"]:
                meta["status"] = "Done" if item["state"] == "closed" else "To Do"
        else:
            require(item["state"] == "open")
            path = f"backlog/tasks/task-{key} - GitHub.md"
            meta = dict(id="TASK-" + key, status="To Do", labels=[], dependencies=[])
            body = "\n## Description\n\n" + block(key, item) + "\n"
        meta["title"] = item["title"]
        updated[path] = render(meta, body)
    updated[INDEX] = json.dumps(incoming, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    return updated


def digest(*values):
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


def exchange(left, right):
    # macOS: RENAME_SWAP меняет местами два непустых каталога на одном томе.
    rename = getattr(ctypes.CDLL(None, use_errno=True), "renamex_np", None)
    require(rename is not None, "Для обмена каталогов нужна macOS.")
    rename.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
    if rename(os.fsencode(left), os.fsencode(right), 0x00000002) != 0:
        raise OSError(ctypes.get_errno(), "Не удалось обменять каталоги доски.")


def publish_batch(state, updated, tip):
    staging = Path(tempfile.mkdtemp(prefix="backlog-", dir=BOARD / ".git"))
    live = BOARD / "backlog"
    staged = staging / "backlog"
    cleanup = True
    try:
        for name, value in sorted(updated.items()):
            path = staging / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(value.encode())
        require(files(staging) == updated and files() == state and head() == tip)
        # При прерывании обмена сохраняем оба дерева до ручной сверки.
        cleanup = False
        exchange(live, staged)
        # Между сверкой и обменом редактор мог сохранить правку в старое дерево.
        try:
            require(files(staging) == state and head() == tip)
        except BaseException:
            require(files() == updated,
                    f"Изменены обе версии плана. Сверьте доску с .git/{staging.name}/backlog.")
            exchange(live, staged)
            cleanup = files(staging) == updated
            raise
        cleanup = True
    finally:
        if cleanup:
            shutil.rmtree(staging)
        else:
            print(f"Сохранена копия для сверки: .git/{staging.name}/backlog.", file=sys.stderr)


def sync(state, known, existing, tip, upstream, confirm):
    incoming = read_issues(known)
    updated = plan(state, known, existing, incoming)
    scan(updated)
    for key, item in incoming.items():
        if item != known.get(key):
            print(f"#{key} {item['state']} {item['title']}", *item["specs"])
    if updated == state:
        print("План актуален.")
        return
    token = digest(state, updated, tip, upstream)
    if not confirm:
        print(f"task backlog:sync CONFIRM={token}")
        return
    require(confirm == token and read_issues(known) == incoming
            and remote() == upstream and head() == tip and files() == state,
            "Данные изменились. Повторите предварительный просмотр.")
    publish_batch(state, updated, tip)


def operate(command, expected):
    require(git("remote", "get-url", "--all", "origin") == origin()
            == git("remote", "get-url", "--push", "--all", "origin"))
    tip = head()
    state = files()
    scan(state)
    known = json.loads(state[INDEX])
    existing = cards(state, known)
    if command in VIEWS:
        subprocess.run(["npx", "--yes", "backlog.md@2.1.1", *VIEWS[command]], cwd=BOARD, check=True)
        return
    upstream = remote()
    if command == "check":
        print(f"HEAD={tip}\nREMOTE={upstream}\nPLAN={digest(tip, upstream, state)}")
        return
    if upstream != EMPTY:
        git("merge-base", "--is-ancestor", upstream, tip)
    if command == "sync":
        sync(state, known, existing, tip, upstream, expected)
        return
    require(expected == digest(tip, upstream, state), "План изменился. Выполните task backlog:check.")
    if command == "commit":
        require(not git("diff", "--cached", "--name-only"))
        git("add", "--", "backlog")
        tree = git("write-tree")
        require(head() == tip and files() == state and remote() == upstream)
        require(set(git("ls-files", "-z").split("\0")[:-1]) == state.keys())
        for name, content in state.items():
            require(run("git", "show", f"{tree}:{name}") == content)
        git("commit", "-m", "Обновить план выпуска")
        require(git("rev-parse", "HEAD^{tree}") == tree)
        print(head())
    elif command == "push":
        require(tip != EMPTY and tip != upstream and not git("status", "--porcelain"))
        history(tip)
        require(head() == tip and remote() == upstream and files() == state)
        hook = BOARD / ".git/hooks/pre-push"
        require(not hook.is_symlink() and hook.read_bytes() == GUARD.read_bytes()
                and os.access(hook, os.X_OK)
                and (BOARD / git("rev-parse", "--git-path", "hooks/pre-push")).resolve() == hook)
        subprocess.run(["git", "push", "--no-follow-tags", "origin", f"{tip}:{REF}"],
                       cwd=BOARD, check=True, env=dict(os.environ, BACKLOG_HEAD=tip, BACKLOG_REMOTE=upstream))
        require(remote() == tip)
        print(tip)
    else:
        raise ValueError


def main(command, expected=""):
    allowed = {"GIT_EDITOR", "GIT_SEQUENCE_EDITOR", "GIT_PAGER", "GIT_TERMINAL_PROMPT"}
    require(not any(k.startswith("GIT_") and k not in allowed for k in os.environ),
            "Запустите задачу вне Git-хука с чистым окружением Git.")
    if command == "init":
        init()
    require(not BOARD.is_symlink() and (BOARD / ".git").is_dir()
            and not (BOARD / ".git").is_symlink() and git("rev-parse", "--show-toplevel") == str(BOARD))
    with (BOARD / ".git/backlog.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        operate("check" if command == "init" else command, expected)


if __name__ == "__main__":
    try:
        main(*sys.argv[1:])
    except (OSError, ValueError, TypeError, KeyError, subprocess.CalledProcessError) as error:
        sys.exit(str(error) if type(error) is ValueError and str(error)
                 else "Ошибка. Проверьте дерево плана, зависимости и доступ к origin перед повтором.")
