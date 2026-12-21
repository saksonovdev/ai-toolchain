"""Локальная часть приёмки. В stdout попадает только отчёт."""

import json
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import unquote, urlsplit


def snapshot():
    if subprocess.check_output(["git", "status", "--porcelain", "--untracked-files=all"]):
        sys.exit("Для приёмки нужна чистая копия.")
    if Path(".local/config/github/manifest.json").exists():
        sys.exit("Для приёмки используйте отдельную копию без привязки Apps.")
    return subprocess.check_output(["git", "rev-parse", "--verify", "HEAD"], text=True).strip()


def links():
    count = 0
    for page in Path("src/content").rglob("*.md"):
        source = page.read_text(encoding="utf-8")
        for target in re.findall(r"\]\(([^()\s]+)\)|^\[[^]]+\]:\s*(\S+)", source, re.M):
            url = urlsplit(target[0] or target[1])
            if url.scheme or url.netloc or not url.path:
                continue
            path = (page.parent / unquote(url.path)).resolve()
            if Path.cwd() not in path.parents or not path.exists():
                sys.exit(f"Проверьте локальную ссылку: {page} → {url.path}")
            count += 1
    if not count:
        sys.exit("Локальные ссылки не найдены. Проверьте состав книги.")
    return f"PASS: проверены пути {count} локальных ссылок"


def main():
    tip = snapshot()
    checks = {"links": links()}
    for key, command in (
        ("lint", ["task", "lint"]),
        ("tests", [sys.executable, "-B", "-m", "unittest", "discover", "-s", "hack/tests"]),
        ("gitleaks", ["task", "gitleaks:history:scan"]),
        ("docker-build", ["task", "docker:mkdocs:build"]),
    ):
        if subprocess.run(command, stdout=sys.stderr).returncode:
            sys.exit(f"Проверка {key} не пройдена. Устраните причину и повторите приёмку.")
        checks[key] = "PASS: " + " ".join(command if key != "tests" else command[1:])
    if snapshot() != tip:
        sys.exit("SHA изменился. Повторите приёмку.")
    print(json.dumps({"sha": tip, "checks": checks, "limitations": ""}, ensure_ascii=False))


if __name__ == "__main__":
    main()
