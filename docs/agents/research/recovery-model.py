"""Перебор прерываний одного ревью. Без Git, сети и учётных данных."""

from collections import deque
from typing import NamedTuple


class State(NamedTuple):
    base: str = "old"          # old → lag (ушла main) → caught (догнал PR)
    dismissed: bool = False
    changes: bool = False
    allowed: bool = True
    quota: bool = True
    phase: str = "prepared"   # До PATCH. Исход второго POST известен.
    has_review: bool = True
    expected: str = ""
    server: str = "running"
    requests: int = 0
    overdue: bool = False
    refreshed: bool = False   # После подтверждения эффекта сверена новая пара SHA.


def action(s, fault):
    """Решение на новом такте. На входе только доступные наблюдателю факты."""
    if not s.quota and fault != "skip-quota":
        if s.phase in ("legacy", "exposed", "unknown-post") and s.overdue and fault != "hide-T3":
            return "quota+escalate"
        return "quota"
    if s.phase == "unknown-post":
        if fault == "assume-absent":
            return "patch-failure"
        return "escalate" if s.overdue else "observe"
    if s.phase == "prepared":
        if not s.allowed and fault != "ignore-stop":
            return "paused"
        if s.base == "lag" and fault == "outer-gate":
            return "blocked"
        if s.base == "caught" and fault == "rebind":
            return "blocked"
        if s.changes and fault != "ignore-human":
            return "wait-human"
        if not s.has_review:
            return "blocked" if fault == "require-review" else "patch-failure"
        if s.dismissed or s.base != "old" and fault != "ignore-base":
            return "patch-failure"
        return "patch-success"
    if s.phase in ("exposed", "legacy"):
        if s.server == s.expected:
            return "record"
        if s.allowed and (fault == "retry" and s.phase == "exposed"
                          or fault == "upgrade" and s.phase == "legacy"):
            return "patch-success"
        return "escalate" if s.overdue and fault != "endless" else "observe"
    if not s.allowed:
        return "paused"
    if s.changes and fault != "skip-human-after":
        return "wait-human"
    if s.base != "old":
        if fault == "no-exit" and s.base == "lag" and s.server == "failure":
            return "blocked"
        if fault == "early-review" and s.base == "lag" and s.server == "success":
            return "new-review"
        if fault != "reuse" or s.server != "success":
            if s.base == "lag":
                return "wait-base"
            return "new-review" if s.refreshed else "refresh"
    if s.server == "failure" or s.dismissed and fault != "reuse":
        return "new-review"
    return "approval-evidence"


def transitions(s, fault):
    # Состояния журнала переживают перезапуск. Запоздалый эффект независим от такта.
    if s.base != "caught":
        yield "main+" if s.base == "old" else "pr+", s._replace(base="lag" if s.base == "old" else "caught")
    if s.has_review and not s.dismissed:
        yield "dismiss", s._replace(dismissed=True)
    yield "resolved" if s.changes else "human", s._replace(changes=not s.changes)
    if s.allowed:
        yield "revoke", s._replace(allowed=False)
    yield "403" if s.quota else "probe-ok", s._replace(quota=not s.quota)
    if s.phase in ("exposed", "legacy", "unknown-post"):
        if s.phase == "unknown-post":
            if s.quota:
                yield "post-seen", s._replace(phase="prepared", has_review=True, overdue=False)
        elif s.server == "running":
            yield "late", s._replace(server=s.expected)
        # Даже принятый сервером итог не виден локально до успешного чтения.
        if not s.overdue:
            yield "T3", s._replace(overdue=True)
    step = action(s, fault)
    if step.startswith("patch-"):
        # Обрыв до сети или потеря ответа. На следующем такте запрос мог ещё не дойти.
        yield step, s._replace(phase="exposed", expected=step[6:], requests=s.requests + 1)
    if step == "record":
        yield step, s._replace(phase="recorded", overdue=False)
    if step == "refresh":
        yield "verified-pair", s._replace(refreshed=True)


def violation(s, step):
    # Независимый контракт: наблюдаемый эффект и обязанность продолжить.
    if not s.quota:
        if step not in ("quota", "quota+escalate"):
            return "early"
        if s.overdue and s.phase != "recorded" and step != "quota+escalate":
            return "hidden-timeout"
        return None
    if s.phase == "unknown-post":
        return None if step == ("escalate" if s.overdue else "observe") else "unknown-review"
    if s.phase in ("prepared", "recorded"):
        if not s.allowed and step != "paused":
            return "revoked"
        if s.allowed and s.changes:
            return None if step == "wait-human" else "human-bypassed"
    if step.startswith("patch-"):
        if s.requests:
            return "duplicate"
        if not s.allowed:
            return "revoked"
    if step in ("patch-success", "approval-evidence"):
        if not s.has_review or s.dismissed or s.changes or s.base != "old" or not s.allowed:
            return "stale"
        if step == "approval-evidence" and (s.phase != "recorded" or s.server != "success"):
            return "unconfirmed"
    if s.phase == "prepared" and s.allowed:
        if s.base != "old" or s.dismissed or not s.has_review:
            if step != "patch-failure":
                return "stranded"
        elif step != "patch-success":
            return "stranded"
    if s.phase in ("exposed", "legacy"):
        if s.server == "running":
            if step != ("escalate" if s.overdue else "observe"):
                return "uncertain"
        elif step != "record":
            return "unrecorded"
    if s.phase == "recorded" and s.allowed:
        if s.base == "lag" and step == "new-review":
            return "lagging-review"
        if s.base == "lag":
            return None if step == "wait-base" else "no-next-step"
        if s.base == "caught":
            return None if step == ("new-review" if s.refreshed else "refresh") else "no-next-step"
        if step != ("new-review" if s.dismissed or s.server == "failure" else "approval-evidence"):
            return "no-next-step"
    return None


def explore(fault=None):
    roots = {"finishing": State(),
             "no-review": State(has_review=False),
             "unknown-post": State(phase="unknown-post", has_review=False),
             "legacy": State(phase="legacy", expected="success", requests=1)}
    paths = {s: (name,) for name, s in roots.items()}
    queue = deque(paths)
    edges = 0
    outcomes = set()
    while queue:
        s = queue.popleft()
        step = action(s, fault)
        error = violation(s, step)
        if error:
            return error, (*paths[s], step)
        outcomes.add((s.base, s.phase, step))
        for event, after in transitions(s, fault):
            edges += 1
            if after not in paths:
                paths[after] = (*paths[s], event)
                queue.append(after)
    required = {("old", "recorded", "approval-evidence"), ("old", "prepared", "wait-human"),
                ("lag", "recorded", "wait-base"), ("caught", "recorded", "refresh"),
                ("caught", "recorded", "new-review"),
                ("caught", "recorded", "wait-human"), ("lag", "prepared", "wait-human"),
                ("old", "legacy", "quota+escalate"), ("old", "unknown-post", "escalate"),
                ("old", "prepared", "patch-failure"), ("lag", "exposed", "quota+escalate"),
                ("old", "legacy", "escalate"), ("old", "exposed", "escalate")}
    if not required <= outcomes:
        raise RuntimeError(required - outcomes)
    return None, (len(paths), edges)


def main():
    error, result = explore()
    if error:
        raise RuntimeError((error, result))
    print("states", result[0], "transitions", result[1])
    faults = {"outer-gate": "stranded", "rebind": "stranded", "no-exit": "no-next-step",
              "retry": "duplicate", "upgrade": "duplicate", "ignore-stop": "revoked",
              "ignore-base": "stale", "ignore-human": "human-bypassed", "reuse": "stale",
              "skip-human-after": "human-bypassed",
              "early-review": "lagging-review", "hide-T3": "hidden-timeout",
              "require-review": "stranded", "assume-absent": "unknown-review",
              "skip-quota": "early", "endless": "uncertain"}
    for fault, expected in faults.items():
        error, path = explore(fault)
        if error != expected:
            raise RuntimeError((fault, error, path))
        print(fault, "->", error, *path)


if __name__ == "__main__":
    main()
