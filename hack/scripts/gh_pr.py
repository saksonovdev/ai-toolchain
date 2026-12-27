"""Публикация PR и ревью, проверка условий rebase merge."""

import re
from urllib.parse import quote

import gh_history
from gh_api import Forbidden, RateLimited, Rejected
from local_config import Failure


def require(condition, reason="Неполные данные GitHub. Обновите снимок и проверьте права App."):
    if not condition:
        raise Failure(reason)


def number(value):
    require(type(value) is int and value > 0, "Проверьте числовой идентификатор GitHub.")
    return value


def text(value):
    require(isinstance(value, str) and value.strip() and "\0" not in value,
            "Проверьте непустые текстовые поля.")
    return value


def sha(value):
    require(re.fullmatch("[0-9a-f]{40}", text(value)), "Укажите полный SHA коммита.")
    return value


def branch(value):
    require(re.fullmatch(r"ai/[A-Za-z0-9_-][A-Za-z0-9_./-]*", text(value))
            and ".." not in value and all(
                part and not part.startswith(".") and not part.endswith((".", ".lock"))
                for part in value.split("/")),
            "Проверьте имя ветки ai/*.")
    return value


def bot(api, user, role):
    expected = api.bots[role]
    return number(user["id"]) == expected["id"] and user["login"] == expected["login"]


def internal(api, repo):
    require(number(repo["id"]) == api.repo_id and repo["full_name"].lower() == api.repo,
            "Репозиторий не совпадает. Проверьте источник и цель PR.")


def pull(api, data, own=True):
    pr = api.get(f"/repos/{api.repo}/pulls/{number(data['pr'])}")
    require(number(pr["number"]) == data["pr"] and pr["state"] == "open"
            and pr["merged"] is False and pr["head"]["sha"] == data["sha"],
            "PR закрыт или изменился. Проверьте актуальный SHA.")
    for side in ("head", "base"):
        internal(api, pr[side]["repo"])
    if own:
        require(bot(api, pr["user"], "develop") and pr["base"]["ref"] == "main",
                "Проверьте авторство develop и целевую ветку main.")
        branch(pr["head"]["ref"])
    return pr


def field(value):
    # Не допускаем дополнительных ссылок на задачи и управляющей разметки.
    require(not re.search(r"[#<>&`\x00-\x1f]|(?i:https?://)", text(value)),
            "Уберите разметку и команды закрытия issue из метаданных PR.")
    return value.strip()


def metadata(api, data):
    change = text(data["change"])
    require(re.fullmatch("[a-z0-9]+(?:-[a-z0-9]+)*", change),
            "Укажите имя изменения OpenSpec через дефис.")
    link = f"https://github.com/{api.repo}/tree/{data['sha']}/openspec/changes/{change}"
    return {"title": field(data["title"]),
            "body": (f"Closes #{number(data['issue'])}\n\nOpenSpec: {link}\n\n"
                     f"Проверки: {field(data['checks'])}\n\nОграничения: {field(data['gaps'])}")}


LINKS = """
query($owner:String!, $name:String!, $number:Int!) {
  repository(owner:$owner, name:$name) {
    issue(number:$number) {
      closedByPullRequestsReferences(first:2) {
        totalCount pageInfo { hasNextPage } nodes { number repository { databaseId } }
      }
    }
  }
}
"""


def unique(api, data, ref):
    owner, name = api.repo.split("/")
    response = api.send("POST", "/graphql", {
        "query": LINKS, "variables": {"owner": owner, "name": name, "number": data["issue"]}})
    links = response["data"]["repository"]["issue"]["closedByPullRequestsReferences"]
    require(links["pageInfo"]["hasNextPage"] is False)
    linked = [(number(node["repository"]["databaseId"]), number(node["number"]))
              for node in complete(links["nodes"], links["totalCount"])]
    require(linked == ([(api.repo_id, data["pr"])] if "pr" in data else []),
            "Проверьте связанные с задачей PR и номер обновляемого PR.")
    matches = []
    for item in api.pages(f"/repos/{api.repo}/pulls?state=open"):
        head = item["head"]
        if ((head["ref"] == ref and number(head["repo"]["id"]) == api.repo_id)
                or re.search(rf"(?im)\b(?:close[sd]?|fix(?:es|ed)?|resolve[sd]?)\s*:?\s*"
                             rf"(?:{re.escape(api.repo)})?#{data['issue']}\b", item["body"] or "")):
            matches.append(number(item["number"]))
    require(matches == ([data["pr"]] if "pr" in data else []),
            "Проверьте открытые PR задачи и ветки. Укажите номер единственного своего PR.")


def owned_commits(api, ref, tip, base, issue):
    root = f"/repos/{api.repo}"
    remote = api.get(f"{root}/git/ref/heads/{quote(ref, safe='/')}")
    require(remote["ref"] == f"refs/heads/{ref}" and remote["object"]["type"] == "commit"
            and remote["object"]["sha"] == tip, "Проверьте опубликованную ветку и SHA.")
    comparison = api.get(f"{root}/compare/main...{tip}")
    # GitHub может ограничить выдачу даже без ссылки на следующую страницу.
    commits = complete(comparison["commits"], comparison["total_commits"])
    require(comparison["base_commit"]["sha"] == base and comparison["status"] in ("ahead", "diverged")
            and number(comparison["ahead_by"]) == len(commits) and commits[-1]["sha"] == tip,
            "Проверьте полноту сравнения ветки с main и SHA вершины.")
    ids = [sha(commit["sha"]) for commit in commits]
    require(len(set(ids)) == len(ids) and base not in ids
            and all(bot(api, commit[key], "develop") for commit in commits for key in ("author", "committer")),
            "Проверьте историю ветки: автором и коммитером каждого коммита должен быть develop.")
    gh_history.verify(api, ref, ids, published=tip, issue=issue)
    return ids


def publish(api, data):
    import gh_issues

    ref = branch(data["branch"])
    payload = metadata(api, data)
    root = f"/repos/{api.repo}"
    unique(api, data, ref)
    if "pr" in data:
        current = pull(api, data)
        require(current["head"]["ref"] == ref
                and text(current["body"]).splitlines()[0] == f"Closes #{data['issue']}",
                "Уточните ветку и привязку PR к задаче.")
        base = sha(current["base"]["sha"])
        method, path, status = "PATCH", f"{root}/pulls/{data['pr']}", 200
    else:
        main = api.get(f"{root}/branches/main")
        require(main["name"] == "main")
        base = sha(main["commit"]["sha"])
        payload.update(head=ref, base="main")
        method, path, status = "POST", f"{root}/pulls", 201
    owned_commits(api, ref, data["sha"], base, data["issue"])
    gh_issues.authorize(api, data)
    result = api.send(method, path, payload, expected=status)
    n = number(result["number"])
    require(n == data.get("pr", n))
    actual = pull(api, dict(data, pr=n))
    require(actual["head"]["ref"] == ref and actual["title"] == payload["title"]
            and actual["body"].replace("\r\n", "\n") == payload["body"],
            "Проверьте опубликованный PR вручную: результат отличается от ожидаемого.")
    return {"pr": n, "sha": data["sha"]}


REQUESTS = """
query($id:ID!) {
  node(id:$id) {
    ... on PullRequest {
      id headRefOid baseRefOid
      reviewRequests(first:100) {
        totalCount pageInfo { hasNextPage }
        nodes { requestedReviewer { __typename ... on Bot { databaseId login } } }
      }
    }
  }
}
"""

REQUEST_REVIEW = """
mutation($id:ID!, $login:String!) {
  requestReviewsByLogin(input:{pullRequestId:$id, botLogins:[$login], union:true}) {
    pullRequest { id }
  }
}
"""


def requested(api, node, data):
    pr = api.send("POST", "/graphql", {"query": REQUESTS, "variables": {"id": node}})["data"]["node"]
    require(pr["id"] == node and pr["headRefOid"] == data["sha"] and pr["baseRefOid"] == data["base_sha"])
    requests = pr["reviewRequests"]
    require(requests["pageInfo"]["hasNextPage"] is False)
    for item in complete(requests["nodes"], requests["totalCount"]):
        actor = item["requestedReviewer"]
        if actor["__typename"] == "Bot" and bot(api, {"id": actor["databaseId"], "login": actor["login"]},
                                                "code-review"):
            return True
    return False


def review_label(api, node, data):
    import gh_issues

    pr = pull(api, data)
    require(pr["node_id"] == node and pr["base"]["sha"] == data["base_sha"]
            and pr["draft"] is False and text(pr["body"]).splitlines()[0] == f"Closes #{data['issue']}")
    users = pr["requested_reviewers"]
    require(isinstance(users, list) and not any(bot(api, user, "code-review") for user in users)
            and not requested(api, node, data), "Сверьте запросы ревью.")
    return gh_issues.role_label(api, data, "code-review")


def request_review(api, data, journal):
    import gh_issues
    import gh_review

    n = number(data["pr"])
    issue = number(data["issue"])
    base = sha(data["base_sha"])
    pr = pull(api, data)
    require(pr["base"]["sha"] == base and pr["draft"] is False
            and text(pr["body"]).splitlines()[0] == f"Closes #{issue}")
    node = text(pr["node_id"])
    unique(api, data, pr["head"]["ref"])
    row = journal.latest(n)
    require(not row or row["status"] not in ("pending", "finishing"),
            "Сначала сверьте незавершённое ревью.")
    pending = requested(api, node, data)
    gh_issues.authorize(api, data)
    if not pending:
        if (row and row["status"] in ("success", "failure") and "review_id" in row
                and row["head"] == data["sha"] and row["base"] == base):
            gh_review.reread(api, row)
            return {"pr": n, "status": "reviewed"}
        try:
            result = api.send("POST", "/graphql", {
                "query": REQUEST_REVIEW, "variables": {"id": node, "login": api.bots["code-review"]["login"]}})
        except (Forbidden, Rejected):
            return review_label(api, node, data)
        require(result["data"]["requestReviewsByLogin"]["pullRequest"]["id"] == node)
        if not requested(api, node, data):
            return review_label(api, node, data)
    return {"pr": n, "status": "requested"}


QUERY = """
query($owner:String!, $name:String!, $number:Int!) {
  repository(owner:$owner, name:$name) {
    pullRequest(number:$number) {
      headRefOid baseRefOid reviewDecision
      reviewThreads(first:100) { totalCount pageInfo { hasNextPage } nodes { isResolved } }
      closingIssuesReferences(first:2) {
        totalCount pageInfo { hasNextPage } nodes { number repository { nameWithOwner } }
      }
    }
  }
}
"""


def complete(items, count):
    require(isinstance(items, list) and type(count) is int and len(items) == count)
    return items


MERGED = """
query($owner:String!, $name:String!, $number:Int!) {
  repository(owner:$owner, name:$name) {
    pullRequest(number:$number) { mergeCommit { oid } merged headRefOid }
  }
}
"""


def graphql_pull(api, data, query):
    owner, name = api.repo.split("/")
    response = api.send("POST", "/graphql", {
        "query": query, "variables": {"owner": owner, "name": name, "number": data["pr"]}})
    require(not response.get("errors"))
    return response["data"]["repository"]["pullRequest"]


def discussions(api, data, base, required_approvals):
    pr = graphql_pull(api, data, QUERY)
    require(pr["headRefOid"] == data["sha"] and pr["baseRefOid"] == base
            and (pr["reviewDecision"] == "APPROVED"
                 or (required_approvals == 0 and pr["reviewDecision"] is None)),
            "Проверьте актуальное одобрение и правила ревью ветки.")
    for key in ("reviewThreads", "closingIssuesReferences"):
        connection = pr[key]
        require(connection["pageInfo"]["hasNextPage"] is False)
        complete(connection["nodes"], connection["totalCount"])
    issues = pr["closingIssuesReferences"]["nodes"]
    require(len(issues) == 1 and number(issues[0]["number"]) == data["issue"]
            and issues[0]["repository"]["nameWithOwner"].lower() == api.repo,
            "Проверьте, что PR закрывает только выбранную задачу.")
    require(all(thread["isResolved"] is True for thread in pr["reviewThreads"]["nodes"]),
            "Разрешите все обсуждения перед слиянием.")
    return pr


def approvals(api, data):
    # REST возвращает ревью в хронологическом порядке. COMMENT не отменяет запрет.
    reviews = api.pages(f"/repos/{api.repo}/pulls/{data['pr']}/reviews")
    blocked = set()
    latest = None
    for item in reviews:
        user, state = item["user"], item["state"]
        uid = number(user["id"])
        require(state in ("APPROVED", "CHANGES_REQUESTED", "COMMENTED", "DISMISSED"))
        if state == "CHANGES_REQUESTED":
            blocked.add(uid)
        elif state == "APPROVED":
            blocked.discard(uid)
        if uid == api.bots["code-review"]["id"]:
            require(bot(api, user, "code-review"))
            latest = item
    require(latest and latest["state"] == "APPROVED" and latest["commit_id"] == data["sha"]
            and not blocked, "Устраните замечания и получите новое одобрение code-review.")
    return reviews, latest


def policy(api):
    root = f"/repos/{api.repo}"
    protection = api.get(f"{root}/branches/main/protection")
    count = protection["required_pull_request_reviews"]["required_approving_review_count"]
    require(type(count) is int and 0 <= count <= 6,
            "Проверьте требование PR и число обязательных одобрений main.")
    required = protection["required_status_checks"]
    contexts = required["contexts"]
    require(required["strict"] is True and isinstance(contexts, list) and "code-review" in contexts
            and len(contexts) >= 2 and isinstance(required["checks"], list)
            and sorted(contexts) == sorted(entry["context"] for entry in required["checks"])
            and len({text(name).casefold() for name in contexts}) == len(contexts),
            "Настройте обязательные проверки main и проверьте доступ к защите ветки.")
    # Учитываем также активные правила поверх классической защиты.
    rules = api.pages(f"{root}/rules/branches/main")
    needed = [(text(entry["context"]), entry["app_id"]) for entry in required["checks"]]
    for rule in rules:
        require(rule["type"] == "required_status_checks",
                "Дополнительные условия слияния нельзя подтвердить. Проверьте правила main вручную.")
        extra = rule["parameters"]["required_status_checks"]
        require(isinstance(extra, list) and extra)
        needed.extend((text(entry["context"]), entry.get("integration_id")) for entry in extra)

    pinned = {}
    reviewer = number(api.review_app_id)
    for name, app in needed:
        previous = pinned.setdefault(name.casefold(), (name, number(app)))
        require((name == "code-review") == (app == reviewer) and previous == (name, app),
                "Закрепите разные App для CI и code-review и устраните противоречия правил.")
    return protection, rules, count, pinned


def checks(api, commit, pinned, *, test_merge=False):
    path = f"/repos/{api.repo}/commits/{commit}"
    runs = api.get(f"{path}/check-runs?filter=latest&per_page=100")
    statuses = api.get(f"{path}/status?per_page=100")
    require(statuses["sha"] == commit)
    by_name = {}
    ids = set()
    for run in complete(runs["check_runs"], runs["total_count"]):
        require(run["head_sha"] == commit and number(run["id"]) not in ids)
        ids.add(run["id"])
        by_name.setdefault(text(run["name"]).casefold(), []).append(run)
    latest = {}
    for status in complete(statuses["statuses"], statuses["total_count"]):
        context = text(status["context"]).casefold()
        require(context not in latest)
        latest[context] = status["state"]
    require("code-review" not in latest, "Уберите одноимённый статус code-review и проверьте источник.")
    if test_merge:
        # Журнал подтверждает отзыв на head, а не на синтетическом коммите.
        require("code-review" not in by_name, "Проверьте источник ревью на тестовом слиянии.")
        if not by_name and not latest:
            return (runs, statuses), None
    else:
        require(len(by_name.get("code-review", [])) == 1,
                "Проверьте, что для head есть ровно один актуальный запуск code-review.")
    # Защита main требует lint. Проверяем также отдельный результат
    # тестов, в том числе при повторном запуске на том же SHA.
    if "lint" in pinned:
        tests = ("tests", pinned["lint"][1])
        require(pinned.get("tests", tests) == tests)
        pinned = {**pinned, "tests": tests}
    for key, (name, app) in pinned.items():
        if test_merge and key == "code-review":
            continue
        matches = by_name.get(key, [])
        require(matches
                and (key not in latest or latest[key] == "success")
                and all(run["name"] == name and number(run["app"]["id"]) == app and run["status"] == "completed"
                        and run["conclusion"] == "success" for run in matches),
                "Проверьте результат и источник каждой обязательной проверки.")
    return (runs, statuses), None if test_merge else by_name["code-review"][0]


def gates(api, data, journal):
    import gh_review

    pr = pull(api, data)
    base = sha(pr["base"]["sha"])
    require(pr["draft"] is False and pr["mergeable"] is True and pr["rebaseable"] is True
            and pr["mergeable_state"] == "clean"
            and text(pr["body"]).splitlines()[0] == f"Closes #{data['issue']}",
            "Проверьте готовность PR к rebase merge и привязку к issue.")
    unique(api, data, pr["head"]["ref"])
    repo = api.get(f"/repos/{api.repo}")
    internal(api, repo)
    main = api.get(f"/repos/{api.repo}/branches/main")
    require(repo["default_branch"] == "main" and repo["allow_rebase_merge"] is True
            and main["name"] == "main" and main["protected"] is True and main["commit"]["sha"] == base,
            "Проверьте защиту и SHA основной ветки main и разрешение rebase merge.")
    commits = owned_commits(api, pr["head"]["ref"], data["sha"], base, data["issue"])
    protection, rules, count, pinned = policy(api)
    head, run = checks(api, data["sha"], pinned)
    ref = f"pull/{data['pr']}/merge"
    remote = api.get(f"/repos/{api.repo}/git/ref/{ref}")
    require(remote["ref"] == f"refs/{ref}" and remote["object"]["type"] == "commit")
    test_sha = sha(remote["object"]["sha"])
    require(test_sha not in (base, data["sha"]))
    test = api.get(f"/repos/{api.repo}/git/commits/{test_sha}")
    require(test["sha"] == test_sha and [parent["sha"] for parent in test["parents"]] == [base, data["sha"]],
            "Тестовое слияние устарело. Обновите снимок PR.")
    test_checks, _ = checks(api, test_sha, pinned, test_merge=True)
    graph = discussions(api, data, base, count)
    reviews, review = approvals(api, data)
    confirmed = gh_review.verify(api, data, base, journal, run, review)
    return (base, test_sha), (pr, commits, protection, rules, head, test_checks, graph, reviews, confirmed)


def merge(api, data, journal):
    import gh_issues

    issue = gh_issues.authorize(api, data)
    first = gates(api, data, journal)
    require(first == gates(api, data, journal), "Состояние PR изменилось. Повторите проверку.")
    excluded_shas, _ = first
    path = f"/repos/{api.repo}/pulls/{data['pr']}"
    require(gh_issues.authorize(api, data) == issue, "Задача изменилась. Проверьте допуск.")
    try:
        result = api.send("PUT", path + "/merge", {"sha": data["sha"], "merge_method": "rebase"})
        require(result["merged"] is True)
        commit = sha(result["sha"])
        require(commit not in excluded_shas)
        main = api.get(f"/repos/{api.repo}/branches/main")
        require(main["name"] == "main" and main["commit"]["sha"] == commit)
        actual = api.get(path)
        require(actual["merged"] is True and actual["state"] == "closed"
                and actual["head"]["sha"] == data["sha"]
                and bot(api, actual["merged_by"], "develop")
                and actual["base"]["ref"] == "main" and number(actual["number"]) == data["pr"])
        merged = graphql_pull(api, data, MERGED)
        require(merged["merged"] is True and merged["headRefOid"] == data["sha"]
                and merged["mergeCommit"]["oid"] == commit)
        closed = api.get(f"/repos/{api.repo}/issues/{data['issue']}")
        require(closed["state"] == "closed" and number(closed["id"]) == issue["id"]
                and number(closed["number"]) == data["issue"] and "pull_request" not in closed)
    except (Failure, KeyError, TypeError, AttributeError, OSError) as exc:
        detail = f" {exc}" if isinstance(exc, RateLimited) else ""
        raise Failure("Слияние не подтверждено. Проверьте PR и issue вручную до повтора." + detail) from None
    return {"pr": data["pr"], "sha": data["sha"], "merge_commit_sha": commit}


THREADS = """
query($owner:String!, $name:String!, $number:Int!) {
  repository(owner:$owner, name:$name) {
    pullRequest(number:$number) {
      id headRefOid baseRefOid state
      reviewThreads(first:100) {
        totalCount pageInfo { hasNextPage }
        nodes { id isResolved viewerCanResolve
          comments(first:1) { totalCount nodes { id } }
        }
      }
    }
  }
}
"""

RESOLVE = """
mutation($id:ID!) {
  resolveReviewThread(input:{threadId:$id}) { thread { id isResolved } }
}
"""


def find_thread(api, data, node, comment):
    pr = graphql_pull(api, data, THREADS)
    require(pr["id"] == node and pr["state"] == "OPEN" and pr["headRefOid"] == data["sha"]
            and pr["baseRefOid"] == data["base_sha"], "Сменились вершины или состояние PR.")
    threads = pr["reviewThreads"]
    require(threads["pageInfo"]["hasNextPage"] is False)
    matches = [t for t in complete(threads["nodes"], threads["totalCount"])
               if t["comments"]["nodes"] == [{"id": comment}]]
    require(len(matches) == 1 and number(matches[0]["comments"]["totalCount"]) == 1,
            "Проверьте корневой комментарий и ответы в обсуждении.")
    return matches[0]


def resolve_thread(api, data, journal):
    import gh_issues
    import gh_review

    require(set(data) == {"issue", "pr", "sha", "base_sha", "source", "snapshot", "cleared",
                          "independent", "fixed", "comment_id"}
            and data["independent"] is True and data["fixed"] is True,
            "Независимый ревьюер должен подтвердить исправление.")
    pr = pull(api, data)
    node = text(pr["node_id"])
    base = sha(data["base_sha"])
    require(pr["base"]["sha"] == base and pr["draft"] is False
            and text(pr["body"]).splitlines()[0] == f"Closes #{number(data['issue'])}")
    unique(api, data, pr["head"]["ref"])
    row = journal.latest(data["pr"])
    require(row and row["status"] == "success" and row["event"] == "APPROVE"
            and row["head"] == data["sha"] and row["base"] == base,
            "Получите одобрение актуальных вершин PR.")
    reviews, latest = approvals(api, data)
    gh_review.check_review(api, row, latest)
    comment_id = number(data["comment_id"])
    comment = api.get(f"/repos/{api.repo}/pulls/comments/{comment_id}")
    require(number(comment["id"]) == comment_id and not comment.get("in_reply_to_id")
            and bot(api, comment["user"], "code-review")
            and any(number(r["id"]) == number(comment["pull_request_review_id"])
                    and bot(api, r["user"], "code-review")
                    and r["state"] in ("CHANGES_REQUESTED", "COMMENTED")
                    for r in reviews[:reviews.index(latest)]),
            "Нужно исходное замечание code-review в этом PR.")
    root = text(comment["node_id"])
    gh_issues.authorize(api, data)
    thread = find_thread(api, data, node, root)
    target = text(thread["id"])
    if thread["isResolved"] is True:
        return {"comment_id": comment_id, "status": "unchanged"}
    require(thread["isResolved"] is False)
    require(thread.get("viewerCanResolve") is True,
            "GitHub не подтвердил право develop закрыть обсуждение (viewerCanResolve).")
    try:
        response = api.send("POST", "/graphql", {"query": RESOLVE, "variables": {"id": target}})
        require(not response.get("errors") and response["data"]["resolveReviewThread"]["thread"]
                == {"id": target, "isResolved": True})
        actual = find_thread(api, data, node, root)
        require(actual["id"] == target and actual["isResolved"] is True)
    except (Failure, KeyError, TypeError, AttributeError, ValueError):
        raise Failure("Сверьте обсуждение и вершины PR в GitHub до повтора.") from None
    return {"comment_id": comment_id, "status": "resolved"}


def run(api, command, data):
    try:
        sha(data["sha"])
        if command == "pr":
            number(data["issue"])
            return publish(api, data)
        if command in ("request-review", "review", "issue-resolve-thread", "merge"):
            import gh_review

            number(data["pr"])
            with gh_review.locked(api) as journal:
                if command == "issue-resolve-thread":
                    return resolve_thread(api, data, journal)
                if command == "request-review":
                    return request_review(api, data, journal)
                if command == "review":
                    return gh_review.publish(api, data, journal)
                number(data["issue"])
                return merge(api, data, journal)
        raise Failure("Укажите команду pr, request-review, review, issue-resolve-thread или merge.")
    except (KeyError, TypeError, AttributeError, ValueError):
        raise Failure("Проверьте поля команды, ответ GitHub и права App.") from None
