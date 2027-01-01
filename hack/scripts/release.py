"""Оценка всей разницы версий и отдельная публикация первого Handbook."""

import hashlib
import json
from pathlib import Path
import re

from agent_workflows import clean_main
from gh_pr import complete, number, require, sha, text
from gh_runtime import GitHub
from local_config import git


TAG = "v0.1.0"
ROADMAP = Path("openspec/changes/ai-toolchain-roadmap")
CHECKS = ("lint", "tests", "links", "navigation", "opencode-greet-two-tests",
          "docker-build", "docker-serve", "mobile", "desktop", "telegram-mn", "gitleaks")
EFFECT = ("Два раздела Handbook ведут от настройки компьютера и первого ответа "
          "OpenCode CLI до изменения greet.sh, двух тестов и локальных проверок. "
          "Сайт запускается в Docker. Для авторов есть отдельный маршрут.")


def history(*args):
    result = git(*args)
    require(result.returncode == 0, "Проверьте полноту истории Git и доступность предыдущего тега.")
    return result.stdout.decode().splitlines()


def bump(version, kinds):
    major, minor, patch = version
    if major and "breaking" in kinds:
        return major + 1, 0, 0
    if {"breaking", "feature"} & set(kinds):
        return major, minor + 1, 0
    return major, minor, patch + 1


def inventory(api, root):
    tags, releases, stable = {}, {}, {}
    for row in api.pages(root + "/tags?per_page=100"):
        name = text(row["name"])
        require(name not in tags)
        tags[name] = sha(row["commit"]["sha"])
    for row in api.pages(root + "/releases?per_page=100"):
        name = text(row["tag_name"])
        require(name not in releases and type(row["draft"]) is bool and type(row["prerelease"]) is bool)
        releases[name] = row
        if not row["draft"] and not row["prerelease"]:
            text(row["published_at"])
            require(name in tags and re.fullmatch(r"v(?:0|[1-9]\d*)(?:\.(?:0|[1-9]\d*)){2}", name),
                    "Сверьте обычные выпуски, их теги и версии.")
            stable[tuple(map(int, name[1:].split(".")))] = name
    return tags, releases, stable


def editorial():
    review = Path("docs/releases/v0.1.0/review.md").read_text(encoding="utf-8")
    rows = re.findall(r"^\| (\d+) \| .*? \| ([^|]+) \|$", review, re.M)
    require([int(i) for i, _ in rows] == list(range(1, 34)),
            "Сверьте номера всех 33 страниц в таблице приёмки.")
    pending = [int(i) for i, status in rows if status.strip() != "🟢 Принято"]
    plan = (ROADMAP / "tasks.md").read_text(encoding="utf-8")
    start = plan.index("Решение владельца: `v0.1.0`")
    section = plan[start:plan.index("\n## ", start)]
    notes = (ROADMAP / "editorial-review.md").read_text(encoding="utf-8")
    entries = re.findall(r"^\| ([AH]\d+) \| ([^|]+) \|", notes, re.M)
    require(len(entries) >= 13 and len(dict(entries)) == len(entries))
    resolved = set()
    for group in re.findall(r"^\*\*([^*\n]+) — исправлен[аоы]?\.\*\*", notes, re.M):
        for prefix, first, last in re.findall(r"([AH])(\d+)(?:–\1(\d+))?", group):
            end = int(last or first)
            require(int(first) <= end <= 999)
            resolved.update(f"{prefix}{i}" for i in range(int(first), end + 1))
    optional = {key for key, priority in entries if priority.strip() == "Необязательно"}
    # H3 относится к дополнительному маршруту локальной модели.
    optional.add("H3")
    pending_notes = sorted(set(dict(entries)) - resolved - optional)
    tasks = re.findall(r"^\s*- \[ \] (.*)", section, re.M)
    # Эти три пункта закрываются проверкой SHA, отчётом и отдельным решением.
    covered = {"Подготовить итоговый коммит с сайтом и повторить приёмку снимка.",
               "Зафиксировать результаты обязательных проверок и ограничения.",
               "Перед согласованной отправкой выполнить `task gitleaks:history:scan`"}
    return {"pending_pages": pending, "editorial_ids": list(dict(entries)),
            "resolved": sorted(resolved), "optional": sorted(optional - resolved),
            "pending_notes": pending_notes, "plan": tasks, "pending_plan": sorted(set(tasks) - covered)}


def ci(api, root, tip, branch):
    pinned = branch["protection"]["required_status_checks"]["checks"]
    require({item["context"] for item in pinned} == {"lint", "code-review"} and len(pinned) == 2)
    # Токен develop с правом Checks: read: анонимный запасной путь не используется.
    data = api.get(f"{root}/commits/{tip}/check-runs?per_page=100")
    runs = complete(data["check_runs"], data["total_count"])
    lint = [run for run in runs if run["name"] == "lint"]
    require(all(run["head_sha"] == tip for run in runs))
    return (len(lint) == 1 and any(item["context"] == "lint" and item["app_id"] == 15368
                                  for item in pinned)
            and lint[0]["app"]["id"] == 15368
            and all(run["status"] == "completed" and run["conclusion"] == "success" for run in runs))


def assess(api, data):
    root = f"/repos/{api.repo}"
    tip = clean_main(api)
    require(history("rev-parse", "--is-shallow-repository") == ["false"])
    branch = api.get(root + "/branches/main")
    require(branch["commit"]["sha"] == tip and branch["protected"] is True)
    green = ci(api, root, tip, branch)
    tags, releases, stable = inventory(api, root)
    issues, pulls = {}, {}
    for item in api.pages(root + "/issues?state=open&per_page=100"):
        key = number(item["number"])
        require(item["state"] == "open" and key not in issues and key not in pulls)
        target = pulls if "pull_request" in item else issues
        target[key] = text(item["title"])
    previous = stable[max(stable)] if stable else None
    base = tags[previous] if previous else None
    if base:
        history("merge-base", "--is-ancestor", base, tip)
    commits = history("rev-list", f"{base}..{tip}" if base else tip)
    blockers = [] if green else ["Проверьте CI на main"]
    confirmed = TAG in stable.values() and matches(api, releases[TAG], tags[TAG])
    if TAG in releases and not confirmed:
        blockers.append("Сверьте описание и SHA первого выпуска через GitHub")
    report = {"sha": tip, "ci": green, "previous": previous, "commits": commits,
              "tags": tags, "issues": issues, "pulls": pulls, "blockers": blockers,
              "tracking": not confirmed or bool(issues)}
    if previous:
        kinds = data.get("changes", {})
        require(isinstance(kinds, dict))
        if set(kinds) != set(commits) or not set(kinds.values()) <= {"internal", "fix", "feature", "breaking"}:
            blockers.append("Классифицируйте каждый коммит от последнего выпуска")
        elif set(kinds.values()) - {"internal"}:
            report["candidate"] = "v" + ".".join(map(str, bump(max(stable), kinds.values())))
        else:
            blockers.append("Нет новых изменений для читателя")
        report["effect"] = data.get("effect", "")
        if not report["effect"] or not accepted(data, tip):
            blockers.append("Для следующей версии сверьте эффект и приёмку по всей разнице")
    else:
        report.update(editorial(), candidate=TAG, effect=EFFECT)
        if report["pending_notes"]:
            blockers.append("Сверьте с #14 замечания: " + ", ".join(report["pending_notes"]))
        if report["pending_plan"]:
            blockers.append("Сверьте с #13 незакрытые пункты плана: " + "; ".join(report["pending_plan"]))
        if report["pending_pages"]:
            blockers.append("Завершите приёмку страниц владельцем")
        for key in (13, 14):
            if key in issues:
                blockers.append(f"Сверьте результат #{key}")
        if TAG in releases or tags.get(TAG, tip) != tip:
            blockers.append("Сверьте конфликт тега или выпуска")
        if not accepted(data, tip):
            blockers.append("Повторите приёмку чистого снимка и приложите результаты для SHA")
    report["decision"] = "ждать" if blockers else "готово к согласованию"
    report["recheck"] = "После устранения препятствий или смены SHA повторите проверку main"
    return report, releases.get(TAG)


def accepted(data, tip):
    evidence = data.get("checks")
    return (data.get("sha") == tip and isinstance(evidence, dict) and set(evidence) == set(CHECKS)
            and all(isinstance(value, str) and value.startswith("PASS: ") and value[6:].strip()
                    for value in evidence.values())
            and isinstance(data.get("limitations"), str) and bool(data["limitations"].strip()))


def description(api, tip):
    body = f"{EFFECT}\n\n[Проверенный снимок](https://github.com/{api.repo}/tree/{tip})"
    return {"tag_name": TAG, "target_commitish": tip, "name": f"Handbook {TAG}",
            "body": body, "draft": False, "prerelease": False}


def matches(api, release, tip):
    return all(release.get(key) == value for key, value in description(api, tip).items())


def materials(api, report, data):
    tip = report["sha"]
    payload = description(api, tip)
    binding = [api.repo_id, payload, data.get("checks"), data.get("limitations"),
               report["issues"], report["pulls"]]
    digest = hashlib.sha256(json.dumps(binding, sort_keys=True).encode()).hexdigest()
    report.update(changelog=f"## {TAG}\n\n{payload['body']}", release=payload,
                  approval=f"Разрешаю тег {TAG} и GitHub Release 0.1.0 на {tip} ({digest})")
    return payload


def authorize(api, root, report, data):
    require(not report["blockers"] and data.get("approval") == report["approval"],
            "Повторите подготовку и сверьте отдельное разрешение владельца.")
    comments = api.pages(root + "/issues/11/comments?per_page=100")
    issue = api.get(root + "/issues/11")
    require(issue["number"] == 11 and issue["state"] == "closed"
            and issue["state_reason"] == "completed" and issue["comments"] == len(comments)
            and all(label["name"] != "agent:paused" for label in issue["labels"])
            and comments and comments[-1]["user"]["id"] == api.owner_id
            and comments[-1]["user"]["type"] == "User"
            and comments[-1]["body"] == report["approval"]
            and text(comments[-1]["created_at"]) == issue["updated_at"]
            and comments[-1]["updated_at"] == comments[-1]["created_at"],
            "Проверьте последнее подтверждение владельца на задаче выпуска.")
    require(clean_main(api) == report["sha"])


def run(api, command, data):
    root = f"/repos/{api.repo}"
    require(api.repo == "saksonovdev/ai-toolchain" and api.repo_id == 1483171763
            and api.owner_id == 226251363, "Проверьте привязку Handbook.")
    # После каждого POST перечитываем состояние. Сетевые ошибки не повторяем.
    step = "start"
    while True:
        report, release = assess(api, data)
        if command == "release-check":
            return report
        payload = materials(api, report, data)
        if command == "release-prepare":
            require(report["previous"] is None, "Первый выпуск уже опубликован.")
            return report
        require(command == "release-publish")
        tip = report["sha"]
        tag = report["tags"].get(TAG)
        if release is not None:
            require(tag is not None and tag == data.get("sha") and matches(api, release, tag)
                    and report["previous"] is not None,
                    "Существующий выпуск отличается. Сверьте его вручную.")
            return {"published": TAG, "sha": tag}
        require(report["previous"] is None and data.get("sha") == tip,
                "Сменился SHA или появился обычный выпуск. Повторите оценку.")
        require(step != "release" and (step == "start" or tag == tip) and tag in (None, tip),
                "Сверьте тег и выпуск через API перед повтором.")
        authorize(api, root, report, data)
        if tag is None:
            created = api.send("POST", root + "/git/refs", {"ref": f"refs/tags/{TAG}", "sha": tip}, 201)
            require(created["ref"] == f"refs/tags/{TAG}" and created["object"]["sha"] == tip)
            step = "tag"
        else:
            created = api.send("POST", root + "/releases", payload, 201)
            require(created["tag_name"] == TAG)
            step = "release"
