"""Локальный коммит и публикация одного снимка ветки разработчика."""

import base64
import os
from pathlib import Path
import re
import subprocess
import tempfile

import gh_pr
import gh_history
from local_config import Failure


GIT = "/usr/bin/git"
ENV = {
    "PATH": "/usr/bin:/bin", "LC_ALL": "C", "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_TERMINAL_PROMPT": "0",
    "GIT_NO_REPLACE_OBJECTS": "1", "GIT_ALLOW_PROTOCOL": "https",
}


def _git(*args, cwd=None, env=ENV, message=None):
    proc = subprocess.run(
        [GIT, "-c", "core.fsmonitor=false", *args], cwd=cwd, env=env,
        input=message or b"", stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        timeout=300, check=False,
    )
    if proc.returncode:
        raise Failure("Git отказал в операции. Проверьте HEAD, историю, индекс и хуки.")
    return proc.stdout.decode().removesuffix("\n")


def _sha(value):
    if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{40}", value) or value == "0" * 40:
        raise Failure("Передайте полный ненулевой SHA Git в нижнем регистре.")
    return value


def _identity(api):
    bot = api.bots["develop"]
    name = bot["login"]
    return name, f"{bot['id']}+{name}@users.noreply.github.com"


def _check_tree(tree):
    if _git("write-tree") != tree:
        raise Failure("Дерево индекса изменилось. Проверьте изменения заново.")


def _guard_hooks(directory, hooks):
    # Git перечитывает индекс после pre-commit. Не даём хуку незаметно
    # добавить файлы к уже проверенному дереву. Остальные хуки сохраняем.
    for hook in hooks.iterdir():
        if hook.name != "pre-commit":
            (directory / hook.name).symlink_to(hook)
    guard = directory / "pre-commit"
    guard.write_text(
        '#!/bin/sh\nset -eu\n"$GH_ORIGINAL_HOOK" "$@"\n'
        'tree=$(/usr/bin/git write-tree)\n[ "$tree" = "$GH_APPROVED_TREE" ]\n'
    )
    guard.chmod(0o700)


def _commit(api, data):
    branch = gh_pr.branch(_git("symbolic-ref", "--short", "HEAD"))
    tree = _sha(data.get("tree"))
    message = data.get("message")
    if (set(data) != {"tree", "message", "cleared"} or api.token is not None
            or not isinstance(message, str) or not message.strip() or "\0" in message):
        raise Failure("Для коммита передайте непустое сообщение и не используйте токен.")
    _check_tree(tree)
    hooks = Path(_git("rev-parse", "--git-path", "hooks")).absolute()
    hook = hooks / "pre-commit"
    if not hook.is_file() or not os.access(hook, os.X_OK):
        raise Failure("Нет исполняемого pre-commit. Установите хук перед коммитом.")
    name, email = _identity(api)
    env = {
        **ENV, **{key: os.environ[key] for key in ("PATH", "HOME") if key in os.environ},
        "GIT_AUTHOR_NAME": name, "GIT_AUTHOR_EMAIL": email,
        "GIT_COMMITTER_NAME": name, "GIT_COMMITTER_EMAIL": email,
        "GH_ORIGINAL_HOOK": str(hook), "GH_APPROVED_TREE": tree,
    }
    # Проверка обязательна даже при неверной настройке списка хуков.
    scan = subprocess.run(
        ["task", "gitleaks:index:scan"], env=env, stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=300, check=False,
    )
    if scan.returncode:
        raise Failure("Не прошла проверка Gitleaks. Проверьте индекс и установку сканера.")
    _check_tree(tree)
    with tempfile.TemporaryDirectory() as tmp:
        _guard_hooks(Path(tmp), hooks)
        if getattr(api, "before_write", None):
            api.before_write()
        _git("-c", f"core.hooksPath={tmp}", "commit", "--file=-",
             f"--author={name} <{email}>", env=env, message=message.encode())
    sha = _sha(_git("rev-parse", "--verify", "HEAD"))
    ident = f"{name} <{email}>"
    if _git("show", "-s", "--no-show-signature", "--format=%T%n%an <%ae>%n%cn <%ce>", sha) != (
        f"{tree}\n{ident}\n{ident}"
    ):
        raise Failure("Коммит не совпадает с проверенным снимком или ботом. Проверьте HEAD.")
    if _git("symbolic-ref", "--short", "HEAD") != branch:
        raise Failure("Ветка изменилась во время коммита. Проверьте HEAD.")
    gh_history.record(api, branch, sha)
    return {"sha": sha, "tree": tree}


def _owned(directory, env, main, tip, identity):
    if _git("cat-file", "-t", tip, cwd=directory, env=env) != "commit":
        raise Failure("Вершина не является коммитом. Проверьте SHA ветки.")
    _git("merge-base", main, tip, cwd=directory, env=env)
    rows = _git(
        "log", "--format=%H%n%an <%ae>%n%cn <%ce>", f"{main}..{tip}", "--",
        cwd=directory, env=env,
    )
    lines = rows.split("\n")
    if not rows or len(lines) % 3 or any(row != identity for i, row in enumerate(lines) if i % 3):
        raise Failure("Нет собственных коммитов или есть чужие. Проверьте историю ветки.")
    return [_sha(row) for row in lines[::3]]


def _check_pulls(api, data, branch, expected):
    try:
        matches = [
            gh_pr.number(item["number"]) for item in api.pages(f"/repos/{api.repo}/pulls?state=open")
            if item["head"]["ref"] == branch and gh_pr.number(item["head"]["repo"]["id"]) == api.repo_id
        ]
        if "pr" in data:
            pr = gh_pr.pull(api, {"pr": data["pr"], "sha": expected})
            if (expected and matches == [data["pr"]] and pr["head"]["ref"] == branch
                    and gh_pr.text(pr["body"]).splitlines()[0] == f"Closes #{gh_pr.number(data['issue'])}"):
                gh_pr.unique(api, data, branch)
                return
        elif not matches:
            return
    except (KeyError, TypeError, AttributeError):
        pass
    raise Failure("Проверьте открытые PR ветки. Укажите номер единственного своего PR.")


def _publish(api, directory, env, ref, sha, expected):
    # Заголовок доступен только изолированному Git и его HTTPS-транспорту.
    auth = base64.b64encode(f"x-access-token:{api.token}".encode()).decode()
    result = _git(
        "-c", "http.followRedirects=false", "-c", "credential.helper=",
        "-c", "core.hooksPath=/dev/null", "push", "--porcelain", "--no-follow-tags",
        "--recurse-submodules=no", f"--force-with-lease={ref}:{expected or ''}",
        f"https://github.com/{api.repo}.git", f"{sha}:{ref}", cwd=directory,
        env={
            **env, "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "http.extraHeader",
            "GIT_CONFIG_VALUE_0": f"Authorization: Basic {auth}",
        },
    )
    # Git может сообщить об успехе без проверки lease при совпадении вершин.
    if not any(line.startswith(("*\t", " \t", "+\t")) for line in result.splitlines()):
        raise Failure("Git не подтвердил обновление. Сверьте удалённую ветку перед повтором.")


def _push(api, data):
    import gh_issues

    branch = gh_pr.branch(data.get("branch"))
    issue = gh_pr.number(data.get("issue"))
    if not api.token or "expected" not in data:
        raise Failure("Проверьте токен develop и передайте expected (null для новой ветки).")
    sha = _sha(data.get("sha"))
    expected = None if data["expected"] is None else _sha(data["expected"])
    ref = f"refs/heads/{branch}"
    _git("check-ref-format", ref)
    if _git("symbolic-ref", "HEAD") != ref or _git("rev-parse", "--verify", "HEAD") != sha:
        raise Failure("Ветка или SHA не совпадает с HEAD. Проверьте рабочую копию.")

    main = api.get(f"/repos/{api.repo}/git/ref/heads/main")
    obj = main.get("object") if isinstance(main, dict) else None
    if not isinstance(obj, dict) or main.get("ref") != "refs/heads/main" or obj.get("type") != "commit":
        raise Failure("Не удалось подтвердить main. Проверьте основную ветку.")
    base = _sha(obj.get("sha"))
    name, email = _identity(api)
    objects = Path(_git("rev-parse", "--git-path", "objects")).resolve(strict=True)
    if os.pathsep in str(objects):
        raise Failure("Используйте путь к хранилищу объектов без разделителя PATH.")
    # Не переносим конфигурацию, refs, grafts, хуки или окружение рабочей копии.
    # Все три вершины должны быть доступны локально; lease сверяет удалённую.
    with tempfile.TemporaryDirectory() as tmp:
        _git("init", "--bare", "--template=", cwd=tmp)
        env = {**ENV, "HOME": tmp, "XDG_CONFIG_HOME": tmp, "GIT_ALTERNATE_OBJECT_DIRECTORIES": str(objects)}
        for tip in (sha, expected):
            if tip is not None:
                commits = _owned(tmp, env, base, tip, f"{name} <{email}>")
                gh_history.verify(api, branch, commits, published=expected, issue=issue)
        _check_pulls(api, data, branch, expected)
        # Снимок открытого PR относится к вершине до push.
        current = dict(data, sha=expected) if "pr" in data and "base_sha" in data else data
        gh_issues.authorize(api, current)
        if getattr(api, "before_write", None):
            api.before_write()
        _publish(api, tmp, env, ref, sha, expected)
        if getattr(api, "before_write", None):
            actual = api.get(f"/repos/{api.repo}/git/ref/heads/{branch}")
            gh_pr.require(actual["ref"] == ref and actual["object"]["sha"] == sha
                          and actual["object"]["type"] == "commit")
        gh_history.record(api, branch, sha, issue=issue)
    return {"branch": branch, "sha": sha}


def run(api, command, data):
    if not isinstance(data, dict) or data.get("cleared") is not True:
        raise Failure("Сначала проверьте допуск к задаче и подтвердите cleared: true.")
    try:
        if command == "commit":
            return _commit(api, data)
        if command == "push":
            return _push(api, data)
    except (OSError, UnicodeError, subprocess.SubprocessError):
        raise Failure("Операция не подтверждена. Проверьте Git, хуки и состояние ветки.") from None
    raise Failure("Выберите commit или push.")
