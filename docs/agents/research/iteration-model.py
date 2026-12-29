"""Конечная модель двух кандидатов. Только данные в памяти, без Git и сети."""

from collections import deque
from typing import NamedTuple


class Job(NamedTuple):
    phase: str = "ready"
    allowed: bool = True
    posts: int = 0
    accepted: bool = False
    repair: bool = False
    assessment: str = ""
    revision: int = 0


class State(NamedTuple):
    jobs: tuple = (Job(), Job())
    owner: int = -1
    main: int = -1
    active: int = -1


def transitions(s, fault):
    for i, job in enumerate(s.jobs):
        def step(phase, **fields):
            jobs = list(s.jobs)
            jobs[i] = job._replace(phase=phase, **fields)
            return s._replace(jobs=tuple(jobs))

        phase = job.phase
        if phase in ("ready", "reserved", "rejected", "corrected", "sent", "open", "tested") and job.allowed:
            yield i, "revoke", step(phase, allowed=False)
        if phase == "ready" and job.allowed and (s.owner == -1 or fault == "race"):
            yield i, "reserve", step("reserved")._replace(owner=i)
        if s.owner != i:
            continue
        # Отдельное решение владельца при доказанном отсутствии эффекта.
        if not job.allowed and not job.repair and (
                phase in ("reserved", "rejected", "corrected") or (phase == "sent" and fault == "forget")):
            yield i, "owner-cancel", step("cancelled")._replace(owner=-1)
        # У обычной выдачи один новый ключ после устранения причины отказа.
        if not job.repair and job.allowed:
            if phase == "rejected" and not job.revision:
                yield i, "correct", step("corrected")
            if phase == "rejected" and job.revision:
                yield i, "escalate", step("needs-review")
            if ((phase == "corrected" and fault != "stuck-ordinary")
                    or (phase == "sent" and fault == "ordinary-unknown")
                    or (phase == "rejected" and job.revision and fault == "third-post")):
                yield i, "renew", step("reserved", revision=job.revision + 1)
        # Один новый запрос по новому решению, только после доказанного отказа
        # без эффекта, устранения причины и всех проверок допуска и возобновления.
        if job.repair and job.revision == 0 and fault != "stuck-repair" and (
                phase == "rejected" or (phase == "sent" and fault == "renew-unknown")):
            yield i, "owner-renew", step("reserved", allowed=True, revision=1)
        if phase == "reserved" and (job.allowed or fault == "stale"):
            # Ответ теряется. Контроллер видит sent в обоих случаях.
            for accepted in (False, True):
                yield i, "post", step("sent", posts=job.posts + 1, accepted=accepted)
            # В отличие от потери ответа есть доказательство отказа без эффекта.
            yield i, "post", step("rejected", posts=job.posts + 1)
        if phase == "sent":
            if job.accepted:
                yield i, "observe", step("open")
            if fault == "repeat" and job.allowed:
                yield i, "post", step("sent", posts=job.posts + 1)
        if phase == "open" and job.allowed:
            yield i, "review+ci", step("tested")
        if job.allowed and (phase == "tested" or (phase == "open" and fault == "untested")):
            owner = -1 if fault == "early" else i
            yield i, "merge", step("merged")._replace(main=i, owner=owner)
        if phase == "merged":
            yield i, "main-ci-pass", step("green")
            yield i, "main-ci-fail", step("red")
        if phase == "green":
            yield i, "assess", step("verified", assessment="ci-pass")
        if phase == "red":
            yield i, "assess", step("blocked", assessment="ci-fail")
            if fault == "skip-report":
                yield i, "skip-report", step("blocked")
        if phase == "verified":
            yield i, "smoke", step("checked")
            yield i, "smoke-fail", step("blocked")
        if phase in ("merged", "verified") and fault == "unverified":
            yield i, "activate", step("delivered")._replace(active=i)
        other = 1 - i
        if phase == "blocked" and s.jobs[other].phase == "ready" and s.jobs[other].allowed:
            # Внешнее решение владельца, только для назначенного ремонта.
            next_state = step("failed")
            jobs = list(next_state.jobs)
            jobs[other] = jobs[other]._replace(phase="reserved", repair=True)
            yield i, "owner-repair", next_state._replace(jobs=tuple(jobs), owner=other)
        if phase == "checked":
            yield i, "activate", step("delivered")._replace(active=i)
        if phase == "delivered":
            yield i, "archive", step("archived")
            if fault == "discard":
                yield i, "cleanup", step("done")._replace(owner=-1)
        if phase == "archived":
            yield i, "cleanup", step("done")._replace(owner=-1)


def violation(before, i, event, after):
    # Проверяем наблюдаемые ограничения независимо от порядка обхода.
    free = ("ready", "done", "failed", "cancelled")
    busy = [k for k, j in enumerate(after.jobs) if j.phase not in free]
    if busy != ([] if after.owner == -1 else [after.owner]):
        return "ownership"
    job = before.jobs[i]
    if event in ("post", "merge") and not job.allowed:
        return "revoked"
    if event == "owner-cancel":
        if (job.allowed or job.repair or job.accepted
                or job.phase not in ("reserved", "rejected", "corrected")
                or (job.phase == "reserved" and job.posts != job.revision)):
            return "cancellation"
    if event == "renew":
        if job.revision:
            return "limit"
        if (job.repair or not job.allowed or job.phase != "corrected" or job.accepted
                or job.posts != 1 or after.jobs[i].revision != 1 or after.owner != i or before.owner != i):
            return "unproven-rejection"
    if event == "owner-repair":
        if not job.assessment or before.main != i:
            return "assessment"
        if after.owner != 1 - i or not after.jobs[after.owner].repair:
            return "handoff"
    if event == "owner-renew" and (
            not job.repair or job.phase != "rejected" or job.accepted or job.posts != 1
            or job.revision or after.owner != i or before.owner != i):
        return "unproven-rejection"
    if any(j.posts > 1 + j.revision for j in after.jobs):
        return "duplicate"
    if after.main != before.main and job.phase != "tested":
        return "candidate"
    if after.active != before.active and (
            job.phase != "checked" or before.main != i or job.assessment != "ci-pass"):
        return "delivery"
    if event == "cleanup" and (before.active != i or job.phase != "archived"):
        return "archive"
    if event in ("main-ci-fail", "smoke-fail") and (after.active != before.active or after.owner != i):
        return "failure"
    return None


def explore(fault=None):
    start = State()
    paths = {start: ()}
    todo = deque([start])
    edges = 0
    while todo:
        state = todo.popleft()
        options = list(transitions(state, fault))
        if state.owner != -1:
            job = state.jobs[state.owner]
            if not job.repair and job.allowed and job.phase in ("rejected", "corrected"):
                expected = "escalate" if job.revision else "correct" if job.phase == "rejected" else "renew"
                if not any(i == state.owner and e == expected for i, e, _ in options):
                    return "no-ordinary-exit", paths[state]
            if job.repair and job.phase == "rejected" and not job.revision and not any(
                    i == state.owner and e == "owner-renew" for i, e, _ in options):
                return "no-repair-exit", paths[state]
        for i, event, after in options:
            edges += 1
            path = paths[state] + (f"{'AB'[i]}:{event}",)
            error = violation(state, i, event, after)
            if error:
                return error, path
            if after not in paths:
                paths[after] = path
                todo.append(after)
    successful = {s.active for s in paths if all(j.phase == "done" for j in s.jobs)}
    cancelled = {(s.active, s.jobs[1 - s.active].posts) for s in paths
                 if {j.phase for j in s.jobs} == {"cancelled", "done"}}
    repaired = {(s.active, s.jobs[1 - s.active].assessment, s.jobs[s.active].revision) for s in paths
                if {j.phase for j in s.jobs} == {"failed", "done"}}
    renewed = {i for s in paths for i, j in enumerate(s.jobs)
               if j.phase == "done" and not j.repair and j.posts == 2 and s.jobs[1 - i].phase == "done"}
    if renewed != {0, 1}:
        raise RuntimeError("После исправления запроса не завершились обе обычные задачи")
    if successful != {0, 1} or cancelled != {(i, posts) for i in (0, 1) for posts in (0, 1, 2)}:
        raise RuntimeError("Не достигнуты обе очередности поставки и отмены")
    if repaired != {(i, report, rev) for i in (0, 1) for report in ("ci-pass", "ci-fail") for rev in (0, 1)}:
        raise RuntimeError("Не достигнуты оба направления ремонта после отказа CI и CD")
    return None, (len(paths), edges)


def main():
    error, result = explore()
    if error:
        raise RuntimeError((error, result))
    print("states", result[0], "transitions", result[1])
    faults = {"race": "ownership", "early": "ownership", "stale": "revoked",
              "repeat": "duplicate", "unverified": "delivery", "discard": "archive",
              "untested": "candidate", "skip-report": "assessment", "forget": "cancellation",
              "stuck-repair": "no-repair-exit", "renew-unknown": "unproven-rejection",
              "stuck-ordinary": "no-ordinary-exit", "ordinary-unknown": "unproven-rejection",
              "third-post": "limit"}
    for fault, expected in faults.items():
        error, path = explore(fault)
        if error != expected:
            raise RuntimeError((fault, error, path))
        print(fault, "->", error, *path)


if __name__ == "__main__":
    main()
