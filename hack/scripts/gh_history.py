"""Локальные подтверждения операций CLI, не загружаемые из Git."""

from local_config import Failure, Store


def journal(api):
    return Store(f"github-history-{api.repo_id}-{api.bots['develop']['id']}")


def entries(data):
    if data is None:
        return {"schema_version": 2, "commits": {}, "pushes": {}}
    if (not isinstance(data, dict) or data.get("schema_version") != 2
            or not all(isinstance(data.get(k), dict) for k in ("commits", "pushes"))):
        raise Failure("Проверьте локальную историю операций GitHub.")
    return data


def record(api, branch, sha, *, issue=None):
    store = journal(api)
    with store.locked() as lock:
        data, previous = store.snapshot()
        history = entries(data)
        if issue is None:
            history["commits"][sha] = branch
        else:
            history["pushes"][branch] = {"sha": sha, "issue": issue}
        with store.stage(history, previous, lock) as pending:
            pending.install()


def verify(api, branch, commits, *, published=None, issue=None):
    history = entries(journal(api).snapshot()[0])
    if not commits or any(history["commits"].get(sha) != branch for sha in commits):
        raise Failure("Нет локального подтверждения коммитов develop для этой ветки.")
    if published is None:
        if branch in history["pushes"]:
            raise Failure("Ветка уже публиковалась. Проверьте прежний SHA или выберите новое имя.")
    elif history["pushes"].get(branch) != {"sha": published, "issue": issue}:
        raise Failure("Не подтверждена предыдущая публикация этой ветки для указанной задачи.")
