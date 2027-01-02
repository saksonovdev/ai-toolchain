"""Допуск к issue. Смысл обсуждения и поручение в чате проверяет агент."""

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
from urllib.parse import quote

from gh_api import Forbidden, Rejected
from local_config import Failure, Store, git


READY = "agent:ready"
PAUSED = "agent:paused"
APPROVE = "approve-development"
RESUME = "resume-development"
UNKNOWN = "Результат не подтверждён. Сверьте GitHub и повторите тот же ввод только для чтения."
LINKS = """
query($owner:String!, $repo:String!, $number:Int!) {
  repository(owner:$owner, name:$repo) {
    databaseId
    issue(number:$number) {
      id
      closedByPullRequestsReferences(first:100) {
        totalCount pageInfo { hasNextPage }
        nodes { number state repository { databaseId } }
      }
    }
  }
}
"""


def require(ok, message="Неполные данные GitHub. Проверьте историю и права доступа."):
    if not ok:
        raise Failure(message)


ISSUE_ACTIONS = ("Исправить", "Добавить", "Обновить", "Удалить", "Уточнить")
ISSUE_OBJECTS = ("код", "тест", "пример", "главу", "требование", "инструкцию", "проверку")
PRIVATE_OR_OPERATIONAL = re.compile(
    r"оператор|администратор|рабоч(?:ее|его|ем) мест|машин|ноутбук|компьютер|локальн|"
    r"каталог|папк|окружени|сесси|сеанс|worktree|workspace|session|localhost|"
    r"запус|загруз|перезагр|перезап|пересоб|переключ|скопир|отправ|"
    r"\b(?:прогон|перенес|перенос|настро|установ|выполн|проверь|"
    r"проверить|разов|попроб|возможн|неясн|уточнить позже|todo|tbd|run|setup|install)|"
    r"\b(?:ses|sid)[ -]|[a-z0-9]{16,}|[0-9a-f]{8}-[0-9a-f]{4}-|\d{5,}", re.I)
# Поручение может быть частью фразы о дефекте и содержать глагол с приставкой.
DIRECT_REQUEST = re.compile(
    r"\b(?:[а-яё]+(?:ите|йте|ьте|[аиыеуяо]ть(?:ся)?)|нужно|надо|следует|просьба|пожалуйста|"
    r"сделай|открой|удали|добавь|исправь|обнови|включи|выключи|сверь|повтори)\b", re.I)


def proposal(data):
    """Собираем только публичные поля. Смысл и самостоятельность PR проверяет агент."""
    error = "Уточните изменение проекта и результат PR. Исключите сведения о рабочем месте."
    fields = {"action", "object", "subject", "problem", "acceptance", "file"}
    allowed = fields | {"source", "labels", "milestone"}
    require(isinstance(data, dict) and fields | {"labels", "milestone"} <= data.keys()
            <= allowed, error)
    require(data["action"] in ISSUE_ACTIONS and data["object"] in ISSUE_OBJECTS, error)
    for key in ("subject", "problem", "acceptance"):
        value = data[key]
        require(isinstance(value, str) and value == value.strip()
                and re.fullmatch(r"[А-Яа-яЁёA-Za-z0-9 ,«»()-]{5,240}", value)
                and not PRIVATE_OR_OPERATIONAL.search(value)
                and not DIRECT_REQUEST.search(value)
                and len(re.findall(r"\b[А-Яа-яЁё]{2,}\b", value)) >= (1 if key == "subject" else 3),
                error)
    require(data["problem"].casefold() != data["acceptance"].casefold()
            and re.search(r"\b(?:возвращает|отклоняет|принимает|показывает|содержит|"
                          r"сохраняет|проходит|завершается|выводит|описывает|объясняет)\b",
                          data["acceptance"], re.I), error)
    from gh_issue_management import proposal_classification

    classification = proposal_classification(data["labels"], data["milestone"])
    title = f'{data["action"]} {data["object"]} {data["subject"]}'
    require(len(title) <= 150, error)
    path = data["file"]
    require(isinstance(path, str) and re.fullmatch(r"[a-zA-Z0-9_./-]{1,240}", path)
            and not {"", ".", ".."}.intersection(path.split("/")), error)
    files = git("ls-tree", "-r", "-z", "--name-only", "HEAD")
    require(files.returncode == 0 and path.encode() in files.stdout.split(b"\0"), error)
    body = (f'## Проблема\n\n{data["problem"]}.\n\n## Изменение\n\n{title}.\n\n'
            f'Связанный файл: `{path}`.\n\n## Приёмка\n\n{data["acceptance"]}.')
    return {"title": title, "body": body, "labels": classification["labels"],
            "milestone": classification["milestone"],
            "classification": {
                "type": classification["type"], "area": classification["area"],
                "priority": classification["priority"],
                "milestone": classification["milestone"],
                "priority_source": classification["priority_source"],
            }}


def number(value):
    require(type(value) is int and value > 0, "Нужен положительный целый номер или ID.")
    return value


def text(value):
    require(isinstance(value, str) and value.strip())
    return value


def timestamp(value):
    require(re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", value))
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")


def check_count(count, items):
    require(type(count) is int and count == len(items))


def actor(user):
    return number(user["id"]), text(user["login"]), text(user["type"])


def permissions(api, users):
    result = {}
    bots = {bot["id"] for bot in api.bots.values()}
    for user in users:
        uid, login, kind = actor(user)
        key = str(uid)
        if key in result:
            require((login, kind) == (result[key]["login"], result[key]["type"]))
            continue
        permission = None
        if kind == "User" and uid not in bots and not login.lower().endswith("[bot]"):
            require(re.fullmatch(r"[A-Za-z0-9-]+", login))
            info = api.get(f"/repos/{api.repo}/collaborators/{login}/permission")
            require(actor(info["user"]) == (uid, login, kind))
            permission = info["permission"]
            require(permission in ("none", "read", "triage", "write", "maintain", "admin"))
        result[key] = {
            "login": login, "type": kind, "permission": permission,
            "trusted": permission in ("write", "maintain", "admin"),
        }
    return result


def label_names(labels):
    require(isinstance(labels, list))
    names = {text(label["name"]).lower() for label in labels}
    check_count(len(labels), names)
    return names


def admission(api, issue, history, reactions):
    labels = label_names(issue["labels"])
    active = {}
    previous = {}
    pause = None
    for event in history:
        action = text(event["event"])
        if action not in ("labeled", "unlabeled"):
            continue
        label = text(event["label"]["name"]).lower()
        if label not in (READY, PAUSED):
            continue
        at = timestamp(event["created_at"])
        actor(event["actor"])
        require(label not in previous or previous[label] < at,
                "Неясен порядок смены меток. Проверьте историю issue.")
        previous[label] = at
        if action == "labeled":
            require(label not in active)
            active[label] = event
            if label == PAUSED:
                pause = at
        else:
            require(label in active)
            del active[label]
    require(set(active) == labels.intersection({READY, PAUSED}),
            "Метки не совпадают с историей. Перечитайте issue.")
    policy = {entry["github_id"]: sorted(entry["permissions"]) for entry in api.approvers}
    policy[str(number(api.owner_id))] = [APPROVE, RESUME]
    signals = {}
    approvals = []
    resumes = []

    def signal(key, user, created_at):
        uid, login, kind = actor(user)
        rights = policy.get(str(uid))
        if (not rights or kind != "User" or login.lower().endswith("[bot]")
                or any(uid == bot["id"] for bot in api.bots.values())):
            return
        if key == "rocket" and uid != api.owner_id:
            key = f"rocket:{uid}"
        require(key not in signals)
        signals[key] = created_at
        if timestamp(created_at) > (pause or datetime.min):
            if APPROVE in rights:
                approvals.append(key)
            if RESUME in rights:
                resumes.append(key)

    if READY in active:
        signal(READY, active[READY]["actor"], active[READY]["created_at"])
    for reaction in reactions:
        if text(reaction["content"]) == "rocket":
            signal("rocket", reaction["user"], reaction["created_at"])
    return {
        "policy": policy, "signals": signals, "fresh_resume": resumes,
        "fresh": approvals if not pause or resumes else [], "paused": PAUSED in active,
        "pause_at": pause.strftime("%Y-%m-%dT%H:%M:%SZ") if pause else None,
    }


def linked_prs(api, issue, history):
    # Связь в Development не обязана сопровождаться ссылкой в тексте PR.
    owner, repo = api.repo.split("/")
    response = api.send("POST", "/graphql", {
        "query": LINKS, "variables": {"owner": owner, "repo": repo, "number": issue["number"]},
    })
    require(not response.get("errors"))
    repository = response["data"]["repository"]
    require(number(repository["databaseId"]) == api.repo_id)
    require(repository["issue"]["id"] == text(issue["node_id"]))
    links = repository["issue"]["closedByPullRequestsReferences"]
    require(isinstance(links["nodes"], list) and links["pageInfo"]["hasNextPage"] is False)
    check_count(links["totalCount"], links["nodes"])
    linked = set()
    seen = set()
    for node in links["nodes"]:
        require(number(node["repository"]["databaseId"]) == api.repo_id)
        state = text(node["state"])
        require(state in ("OPEN", "CLOSED", "MERGED"),
                "Неизвестное состояние связанного PR. Сверьте ответ GitHub.")
        item = number(node["number"])
        seen.add(item)
        if state == "OPEN":
            linked.add(item)
    check_count(links["totalCount"], seen)
    for event in history:
        if event["event"] == "cross-referenced":
            source = event["source"]["issue"]
            if "pull_request" in source and source["repository_url"].lower() == (
                    f"https://api.github.com/repos/{api.repo}"):
                state = text(source["state"])
                require(state in ("open", "closed"))
                item = number(source["number"])
                if state == "open":
                    linked.add(item)
    return sorted(linked)


def read_issue(api, n, *, allow_closed=False):
    issue = api.get(f"/repos/{api.repo}/issues/{n}")
    state = issue["state"]
    require(number(issue["number"]) == n and "pull_request" not in issue
            and state in ("open", "closed") and (state == "open" or allow_closed),
            "Выберите открытый issue. Для просмотра закрытой задачи укажите allow_closed: true.")
    number(issue["id"])
    return issue


def discussion(api, item, users, *, pull=False):
    root = f"/repos/{api.repo}"
    n = number(item["number"])
    text(item["title"])
    require(item["body"] is None or isinstance(item["body"], str))
    users.append(item["user"])
    history = api.pages(f"{root}/issues/{n}/timeline")
    for event in history:
        text(event["event"])
        if event.get("actor"):
            users.append(event["actor"])
    comments = api.pages(f"{root}/issues/{n}/comments")
    check_count(item["comments"], comments)
    result = {"history": history, "comments": comments}
    if pull:
        result["reviews"] = api.pages(f"{root}/pulls/{n}/reviews")
        result["inline"] = api.pages(f"{root}/pulls/{n}/comments")
        check_count(item["review_comments"], result["inline"])
    for group in ("comments", "reviews", "inline"):
        entries = result.get(group, [])
        check_count(len(entries), {number(entry["id"]) for entry in entries})
        for entry in entries:
            users.append(entry["user"])
            require(isinstance(entry["body"], str) or (group == "reviews" and entry["body"] is None))
    return result


def read_pull(api, target):
    pr = api.get(f"/repos/{api.repo}/pulls/{target}")
    require(number(pr["number"]) == target and pr["state"] == "open"
            and number(pr["base"]["repo"]["id"]) == api.repo_id)
    number(pr["id"])
    sha = text(pr["head"]["sha"])
    require(re.fullmatch("[0-9a-f]{40}", sha))
    # Полный объект PR содержит изменчивые поля mergeable и статистику репозитория.
    fields = ("id", "number", "title", "body", "user", "updated_at", "comments", "review_comments")
    return {"pr": {key: pr[key] for key in fields}, "sha": sha, "base_sha": text(pr["base"]["sha"])}


def inspect_issue(api, data, *, allow_closed=False):
    n = number(data["issue"])
    number(api.owner_id)
    number(api.repo_id)
    issue = read_issue(api, n, allow_closed=allow_closed)
    users = []
    details = discussion(api, issue, users)
    reactions = api.pages(f"/repos/{api.repo}/issues/{n}/reactions")
    check_count(issue["reactions"]["total_count"], reactions)
    check_count(len(reactions), {number(entry["id"]) for entry in reactions})
    status = admission(api, issue, details["history"], reactions)
    linked = linked_prs(api, issue, details["history"])
    targets = set(linked)
    if "pr" in data:
        targets.add(number(data["pr"]))
    pulls = []
    for target in sorted(targets):
        pull = read_pull(api, target)
        pulls.append({**pull, **discussion(api, pull["pr"], users, pull=True)})
    result = {
        "repo": api.repo, "repo_id": api.repo_id, "owner_id": api.owner_id,
        "issue": issue, **details, "reactions": reactions, "admission": status,
        "linked": linked, "pulls": pulls, "actors": permissions(api, users),
    }
    for pull in pulls:
        require(read_pull(api, pull["pr"]["number"]) == {k: pull[k] for k in ("pr", "sha", "base_sha")},
                "PR изменился. Получите новый снимок.")
    require(read_issue(api, n, allow_closed=allow_closed) == issue, "Issue изменился. Получите новый снимок.")
    encoded = json.dumps(result, sort_keys=True, separators=(",", ":"), allow_nan=False)
    result["snapshot"] = hashlib.sha256(encoded.encode()).hexdigest()
    return result


def verified(api, data, *, resume=False):
    require(data["source"] in ("chat", "queue") and data["cleared"] is True,
            "Укажите источник и подтвердите проверку актуальных указаний.")
    view = inspect_issue(api, data)
    require(data["snapshot"] == view["snapshot"],
            "Снимок не совпадает. Перечитайте задачу и обсуждения.")
    if "pr" in data and "base_sha" in data:
        require(any(p["pr"]["number"] == data["pr"] and p["sha"] == data["sha"]
                    and p["base_sha"] == data["base_sha"] for p in view["pulls"]),
                "Вершины PR не совпадают со снимком.")
    status = view["admission"]
    require(status["paused"] == resume,
            "Проверьте состояние agent:paused. Для снятия паузы используйте resume.")
    if status["pause_at"]:
        require(status["fresh_resume"], "После паузы нужен новый сигнал с resume-development.")
    if data["source"] == "queue":
        require(status["fresh"], "Для очереди нужен действующий сигнал с approve-development.")
    return view["issue"]


def authorize(api, data):
    return run(api, "authorize", data)


def role_label(api, data, role):
    key = "issue" if role == "develop" else "pr"
    n = number(data[key])
    path = f"/repos/{api.repo}/issues/{n}/labels"
    label = f"agent:{role}"
    labels = label_names(api.pages(path))
    authorize(api, data)
    if label not in labels:
        api.send("POST", path, {"labels": [label]})
        require(label in label_names(api.pages(path)), "GitHub не подтвердил резервную метку.")
    return {key: n, "status": "labeled", "label": label}


def assign(api, data):
    issue = verified(api, data)
    target = api.bots["develop"]

    def assigned(item):
        require(isinstance(item["assignees"], list))
        return any(number(user["id"]) == target["id"] and user["login"] == target["login"]
                   and user["type"] == "Bot" for user in item["assignees"])

    n = issue["number"]
    if not assigned(issue):
        try:
            api.send("POST", f"/repos/{api.repo}/issues/{n}/assignees",
                     {"assignees": [target["login"]]}, expected=201)
        except (Forbidden, Rejected):
            require(not assigned(read_issue(api, n)), "Сверьте исполнителей issue.")
            return role_label(api, data, "develop")
        actual = read_issue(api, n)
        require(actual["id"] == issue["id"] and assigned(actual),
                "GitHub не подтвердил назначение develop. Сверьте исполнителей issue.")
    return {"issue": n, "assignee": target["login"]}


def backlog_issues(api, data):
    """Возвращаем только публичные поля карточек, без текстов обсуждений."""
    root = f"/repos/{api.repo}"
    repo = api.get(root)
    require(repo["id"] == api.repo_id and repo["private"] is False
            and repo["full_name"] == api.repo == data["repo"])
    known = data["known"]
    require(isinstance(known, dict) and all(str(number(int(k))) == k and number(v)
                                           for k, v in known.items()))
    items = api.pages(root + "/issues?state=open")
    check_count(repo["open_issues_count"], items)
    require(len({number(i["number"]) for i in items}) == len(items)
            and all(i["state"] == "open" for i in items))
    issues = {str(i["number"]): i for i in items if "pull_request" not in i}
    for key in known.keys() - issues.keys():
        item = api.get(f"{root}/issues/{key}")
        require(item["state"] == "closed" and "pull_request" not in item)
        issues[key] = item
    result = {}
    for key, item in issues.items():
        n = number(item["number"])
        if n in (15, 16, 17, 18, 19, 28):
            continue
        url = f"https://github.com/{api.repo}/issues/{n}"
        uid = number(item["id"])
        require(str(n) == key and item["html_url"] == url and known.get(key, uid) == uid)
        title = text(item["title"])
        require(not re.search(r"[\x00-\x1f\x7f<>]|(?:/Users/|/home/|/private/|/tmp/|~/|"
                              r"[\w.-]+@[\w.-]+\.|https?://|(?:token|secret|password)\s*[:=])",
                              title, re.I), f"Проверьте публичность заголовка #{n}.")
        body = item["body"]
        require(body is None or isinstance(body, str))
        paths = sorted(set(re.findall(
            r"\bopenspec/(?:changes|specs)/[a-z0-9]+(?:-[a-z0-9]+)*(?=[/\s)`#.,]|$)", body or "")))
        result[key] = dict(id=uid, title=title, url=url, state=item["state"],
                           specs=[f"https://github.com/{api.repo}/tree/main/{p}" for p in paths])
    require(len({v["id"] for v in result.values()}) == len(result))
    return result


def created_issue(api, payload, classification, response=None):
    def matches(item):
        if not isinstance(item, dict) or "pull_request" in item or item.get("state") != "open":
            return False
        if item.get("title") != payload["title"] or item.get("body") != payload["body"]:
            return False
        bot = api.bots["develop"]
        if "user" in item and actor(item["user"]) != (bot["id"], bot["login"], "Bot"):
            return False
        labels = item.get("labels")
        if labels is not None:
            if not isinstance(labels, list) or sorted(
                    text(label["name"]) for label in labels) != sorted(payload["labels"]):
                return False
        milestone = item.get("milestone")
        if milestone is not None:
            if not isinstance(milestone, dict) or milestone.get("title") != classification["milestone"]:
                return False
        return type(item.get("number")) is int and type(item.get("id")) is int

    if matches(response):
        return response
    found = [item for item in api.pages(f"/repos/{api.repo}/issues?state=open") if matches(item)]
    require(len(found) <= 1, UNKNOWN)
    return found[0] if found else None


def create_issue(api, data):
    require(data.get("source") == "chat",
            "Для создания issue нужно поручение владельца в текущем чате.")
    allowed = {"action", "object", "subject", "problem", "acceptance", "file",
               "source", "labels", "milestone", "request_id", "cleared"}
    require(set(data) <= allowed and {"labels", "milestone", "request_id"} <= data.keys(),
            "Передайте классификацию, request_id и поручение владельца.")
    require(data.get("cleared", True) is True,
            "Подтвердите проверку актуальных указаний.")
    require(isinstance(data["request_id"], str)
            and re.fullmatch(r"[0-9a-f]{32}", data["request_id"]),
            "Укажите unique request_id из 32 строчных шестнадцатеричных цифр.")
    preview = proposal({key: value for key, value in data.items()
                        if key not in ("request_id", "cleared")})
    classification = preview.pop("classification")
    labels = preview.pop("labels")
    milestone_title = preview.pop("milestone")
    from gh_issue_management import digest, milestones
    import agent_workflows as flow

    require(Path(".git").is_dir() and not Path(".git").is_symlink(),
            "Используйте доверенную основную копию с журналами.")
    primary, maintenance = flow.dispatch(flow.PRIMARY), flow.dispatch(flow.MAINTENANCE)
    with primary.locked(), maintenance.locked():
        flow.check_journals()
        flow.clean_main(api)
        available = milestones(api)
        require(milestone_title in available, "Выберите доступный этап выпуска.")
        payload = {**preview, "labels": labels, "milestone": available[milestone_title]}
        store = Store(f"github-issue-{api.repo_id}-create")
        with store.locked() as lock:
            history, previous = store.snapshot()
            if previous is None:
                history = {}
            require(isinstance(history, dict) and (history or previous is None), UNKNOWN)
            key = data["request_id"]
            row = history.get(key)
            if key in history:
                require(row["hash"] == digest(data) and row["bot"] == api.bots["develop"]["id"],
                        "Запрос изменился. Для сверки передайте исходные поля.")
                if "result" in row:
                    return row["result"]
                found = created_issue(api, payload, classification)
                require(found is not None, UNKNOWN)
                result = found
                saved, previous = store.snapshot()
                require(saved == history, UNKNOWN)
                row.update(result=result, finished=datetime.now(timezone.utc).isoformat())
                flow.save(store, lock, previous, history)
                return result
            require(all("result" in old for old in history.values()), UNKNOWN)
            row = history[key] = {
                "repo_id": api.repo_id, "bot": api.bots["develop"]["id"],
                "hash": digest(data), "operation": "create-issue",
                "started": datetime.now(timezone.utc).isoformat(),
                "target": {"title": payload["title"], "body": payload["body"],
                           "labels": payload["labels"], "milestone": classification["milestone"]},
            }
            flow.save(store, lock, previous, history)
            response = None
            try:
                response = api.send("POST", f"/repos/{api.repo}/issues", payload, expected=201)
            except Failure:
                # После таймаута GitHub мог создать задачу.
                pass
            result = created_issue(api, payload, classification, response)
            if result is None:
                raise Failure(UNKNOWN)
            saved, previous = store.snapshot()
            require(saved == history, UNKNOWN)
            row.update(result=result, finished=datetime.now(timezone.utc).isoformat())
            flow.save(store, lock, previous, history)
            return result


def run(api, command, data):
    root = f"/repos/{api.repo}/issues"
    try:
        require(isinstance(data, dict))
        if command == "backlog-issues":
            return backlog_issues(api, data)
        if command == "authorize":
            return verified(api, data)
        if command == "assign":
            return assign(api, data)
        if command == "queue":
            return [item for item in api.pages(f"{root}?state=open")
                    if "pull_request" not in item and item["state"] == "open"]
        if command == "manage-issue":
            from gh_issue_management import manage
            return manage(api, data)
        if command == "issue":
            view = inspect_issue(api, data, allow_closed=data.get("allow_closed") is True)
            if data.get("workspace_base") is True:
                # Отдельное чтение с ролью develop также для локального
                # commit и ревью. Снимок обсуждения остаётся совместимым.
                from agent_workflows import protected_main

                view["workspace_base"] = protected_main(api)
            return view
        if command == "create-issue":
            return create_issue(api, data)
        if command in ("pause", "resume"):
            n = number(data["issue"])
            path = f"{root}/{n}/labels"
            if command == "pause":
                # При потере доступа к обсуждению остановка всё ещё допустима.
                read_issue(api, n)
                labels = api.send("POST", path, {"labels": [PAUSED]})
            else:
                verified(api, data, resume=True)
                labels = api.send("DELETE", f"{path}/{quote(PAUSED)}", None)
            require((PAUSED in label_names(labels)) == (command == "pause"),
                    "GitHub не подтвердил смену метки. Проверьте agent:paused вручную.")
            return {"issue": n, "paused": command == "pause"}
        raise Failure("Неизвестная команда. Проверьте имя операции с issue.")
    except (KeyError, ValueError, TypeError, AttributeError, OverflowError, RecursionError):
        raise Failure("Неполные или неверные данные. Проверьте ввод и ответы GitHub.") from None
