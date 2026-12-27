"""Подсчёт вызовов на фикстурах ai-toolchain 540da9d без сети и Keychain."""

from collections import Counter
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
import sys
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "hack" / name) for name in ("tests", "scripts")]
import test_gh_cli as cli
import test_gh_issues as issues
import workspace


def apps():
    gh = cli.gh
    cfg = deepcopy(cli.CFG)
    target = {
        "repo": "example/work", "repo_id": 20, "visibility": "public",
        "origin": "https://github.com/example/work.git",
        "app_ids": {role: entry["app_id"] for role, entry in cfg["apps"].items()},
    }
    api = cli.TwoApps().personal("public")
    with patch.object(gh, "app_jwt", side_effect=["develop", "code-review"] * 2 + ["develop"]):
        gh.verify_both(api, cfg, cli.KEYS, enrollment=target)
        api.log.clear()
        gh.verify_both(api, cfg, cli.KEYS)
        print("both", len(api.log), "anonymous", sum(c[3] is None for c in api.log))
        api.log.clear()
        gh.verify_role(api, cfg, "develop", cli.KEYS["develop"], target=target,
                       check_public_access=False)
        print("role", len(api.log), "anonymous", sum(c[3] is None for c in api.log))

    for role in ("develop", "code-review"):
        limited_status(cfg, role)


def limited_status(cfg, role):
    """Первая ошибка на выбранной роли. Вторая проверка до сброса того же окна."""
    gh = cli.gh
    start = int(datetime(2026, 1, 1, 10, tzinfo=timezone.utc).timestamp())
    reset = start + 35 * 60
    headers = {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": str(reset)}
    for attempt in (0, 1):
        api = cli.TwoApps().personal("public")
        # После исчерпания общего окна недоступна уже первая публичная проба.
        denied = role if not attempt else "develop"
        transport = object.__new__(gh.GitHub)
        transport.tls = object()
        with patch.object(gh.time, "time", return_value=start + attempt * 300), \
                patch.object(gh.http.client, "HTTPSConnection") as factory, \
                patch.object(gh, "app_jwt", side_effect=["develop", "code-review"]):
            response = factory.return_value.getresponse.return_value
            response.status = 403
            response.getheader.side_effect = headers.get
            path = "/apps/" + denied
            try:
                transport.call("Публичная доступность", "GET", path, None, expected=404)
            except gh.RateLimited as exc:
                if exc.until != reset:
                    raise RuntimeError("Транспорт не сохранил срок сброса") from exc
                api.apps[denied].responses[path] = exc
            try:
                gh.verify_both(api, cfg, cli.KEYS)
            except gh.Failure as exc:
                print("limit", role, "+" + str(attempt * 5), "min", "failed", denied,
                      type(exc).__name__, "until", getattr(exc, "until", None),
                      "anonymous", sum(c[3] is None for c in api.log))
            else:
                raise RuntimeError("Проверка ошибочно прошла при недоступной пробе")


class Reads(issues.Fixture):
    def __init__(self):
        super().__init__()
        self.calls = Counter()
        self.resources[issues.ROOT + "/releases"] = []

    def get(self, path):
        self.calls[path] += 1
        return super().get(path)

    pages = get

    def send(self, method, path, payload, expected=200):
        if (method, path) != ("POST", "/graphql"):
            raise RuntimeError("Ожидалось только чтение")
        self.calls[path] += 1
        return super().send(method, path, payload, expected)

    def report(self, name):
        queries = self.calls["/graphql"]
        print(name, "REST", sum(self.calls.values()) - queries, "GraphQL", queries,
              "lists", self.calls[issues.ROOT + "/issues?state=open"])


def queue():
    for linked in (False, True):
        api = Reads()
        if linked:
            api.links.update(totalCount=1, nodes=[
                {"number": 8, "state": "OPEN", "repository": {"databaseId": 10}},
            ])
        workspace.flow.gh_issues.run(api, "issue", {"issue": 7})
        api.report("issue+PR" if linked else "issue")
    with patch.object(workspace, "pending", return_value=None), \
            patch.object(workspace, "REPO", issues.Fixture.repo), \
            patch.object(workspace, "oc", side_effect=RuntimeError("Неожиданный вызов")):
        api = Reads()
        result = workspace.tick(api, {"enabled": True, "last_main": "a" * 40}, "a" * 40)
        api.report("tick/" + result)


if __name__ == "__main__":
    apps()
    queue()
