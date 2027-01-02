"""Локальные команды обращения к SchedulerAgent и решений без ключей GitHub."""

import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import decisions


COMMANDS = ("context", "request", "pending", "show", "decide", "answer", "result",
            "reconcile", "report")


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def read_data():
    raw = sys.stdin.buffer.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024:
        decisions.require(False, "Слишком большой объект JSON для обращения.")
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    except (ValueError, UnicodeError, RecursionError):
        raise decisions.Failure("Проверьте JSON обращения и решений.") from None
    decisions.require(isinstance(data, dict), "Нужен один объект JSON.")
    return data


def main(argv):
    decisions.require(len(argv) == 1 and argv[0] in COMMANDS,
                      "Укажите команду: context, request, pending, show, decide, answer, "
                      "result, reconcile или report.")
    command = argv[0]
    if command == "report":
        print(json.dumps(decisions.report(), ensure_ascii=False))
        return 0
    data = read_data()
    if command == "context":
        import workspace

        context = decisions.trusted_context(data, oc=workspace.oc, now=int(time.time()))
        public = {key: context[key] for key in
                  ("repo_id", "route", "role", "session", "issue", "pr", "sha", "attempt",
                   "generation", "engagement", "step", "scheduler", "conditions")}
        public["unknown"] = context["unknown"]
        print(json.dumps(public, ensure_ascii=False))
        return 0
    import workspace

    oc = workspace.oc
    now = int(time.time())
    if command == "request":
        value = decisions.request(data, oc=oc, now=now)
    elif command == "pending":
        value = decisions.pending(data, oc=oc, now=now)
    elif command == "show":
        value = decisions.show(data, oc=oc)
    elif command == "decide":
        value = decisions.decide(data, oc=oc, now=now)
    elif command == "answer":
        value = decisions.answer(data, oc=oc, now=now)
    elif command == "result":
        value = decisions.result(data, oc=oc, now=now)
    else:
        value = decisions.reconcile(data, oc=oc, now=now)
    print(json.dumps(value, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except decisions.Failure as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        sys.exit(2)
