"""Чтение опубликованного плана без рабочей копии доски."""

import json
import re
import subprocess
import sys
import tempfile

import backlog
from gh_issues import number, require
from local_config import Failure, git


def tip(api):
    branch = api.get(f"/repos/{api.repo}/branches/backlog")
    sha = branch["commit"]["sha"]
    require(branch["name"] == "backlog" and re.fullmatch("[0-9a-f]{40}", sha),
            "Проверьте вершину опубликованной ветки backlog.")
    return sha


def fetch(repo, sha):
    with tempfile.TemporaryDirectory() as directory:
        def read(*args):
            result = git("-C", directory, *args)
            require(result.returncode == 0, "Не удалось прочитать backlog. Проверьте публикацию.")
            return result.stdout.decode()

        read("init", "--bare", "--template=")
        read("fetch", "--no-tags", "--depth=1", f"https://github.com/{repo}.git", backlog.REF)
        require(read("rev-parse", "FETCH_HEAD").strip() == sha, "План изменился. Повторите выбор.")
        files = {}
        for entry in read("ls-tree", "-rz", sha).split("\0")[:-1]:
            mode, path = entry.split("\t", 1)
            require(mode.startswith("100644 blob ") and backlog.allowed_file(path))
            files[path] = read("cat-file", "blob", mode.split()[2])
        return files


def unique(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs), "Уберите повторяющиеся поля реестра доски.")
    return result


def snapshot(api):
    repo = api.get(f"/repos/{api.repo}")
    require(repo["id"] == api.repo_id and repo["full_name"] == api.repo
            and repo["private"] is False and re.fullmatch(r"[\w.-]+/[\w.-]+", api.repo))
    sha = tip(api)
    files = fetch(api.repo, sha)
    require(files[backlog.CONFIG] == backlog.SETTINGS)
    records = json.loads(files[backlog.INDEX], object_pairs_hook=unique)
    require(isinstance(records, dict))
    for key, item in records.items():
        require(re.fullmatch("[1-9][0-9]*", key) and number(item["id"])
                and item["url"] == f"https://github.com/{api.repo}/issues/{key}")
    require(len({item["id"] for item in records.values()}) == len(records))
    cards = backlog.cards(files, records, allow_missing=True)
    return sha, {int(k): (records[k]["id"], meta) for k, (_, meta, _) in cards.items()}


def rank(meta):
    labels = meta.get("labels", [])
    ordinal = meta.get("ordinal", float("inf"))
    require(isinstance(labels, list) and all(isinstance(label, str) for label in labels)
            and ("ordinal" not in meta or type(ordinal) is int))
    priorities = set(labels) & {"P0", "P1", "P2", "P3"}
    if len(priorities) <= 1:
        return next(iter(priorities), "P2"), ordinal


def ready(api, cards, n):
    # Повторный узел в текущем пути означает цикл. Общие предки допустимы.
    path = set()
    checked = set()
    stack = [(n, False)]
    while stack:
        key, leaving = stack.pop()
        if leaving:
            path.remove(key)
            checked.add(key)
            continue
        if key in checked:
            continue
        if key not in cards:
            print(f"Пропуск #{n}: нет карточки зависимости #{key}.", file=sys.stderr)
            return False
        if key in path:
            print(f"Пропуск #{n}: цикл зависимостей через #{key}.", file=sys.stderr)
            return False
        uid, meta = cards[key]
        if key != n:
            issue = api.get(f"/repos/{api.repo}/issues/{key}")
            require(number(issue["number"]) == key and number(issue["id"]) == uid
                    and "pull_request" not in issue and issue["state"] in ("open", "closed"))
            if issue["state"] != "closed":
                print(f"Пропуск #{n}: зависимость #{key} открыта.", file=sys.stderr)
                return False
        path.add(key)
        stack.append((key, True))
        deps = meta.get("dependencies", [])
        require(isinstance(deps, list))
        for dep in deps:
            require(isinstance(dep, str) and re.fullmatch("TASK-[1-9][0-9]*", dep))
            stack.append((int(dep[5:]), False))
    return True


def candidates(api, numbers):
    try:
        sha, cards = snapshot(api)
        ordered = []
        for n in numbers:
            if n not in cards:
                print(f"Пропуск #{n}: добавьте карточку на доску.", file=sys.stderr)
                continue
            order = rank(cards[n][1])
            if order is None:
                print(f"Пропуск #{n}: оставьте один приоритет.", file=sys.stderr)
                continue
            ordered.append((order, n))
        return sha, cards, [n for _, n in sorted(ordered)]
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError, OSError, subprocess.SubprocessError):
        raise Failure("Не удалось проверить снимок backlog. Сверьте реестр и карточки.") from None
