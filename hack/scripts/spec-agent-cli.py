"""Локальные команды SpecAgent без ключей GitHub и OpenCode."""

import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import spec_agent


COMMANDS = ("record", "question", "status", "report")


def read_data():
    raw = sys.stdin.buffer.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024:
        spec_agent.require(False, "Слишком большой объект JSON для SpecAgent.")
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    except (ValueError, UnicodeError, RecursionError):
        raise spec_agent.Failure("Проверьте JSON результата SpecAgent.") from None
    spec_agent.require(isinstance(data, dict), "Нужен один объект JSON для SpecAgent.")
    return data


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def main(argv):
    spec_agent.require(len(argv) == 1 and argv[0] in COMMANDS,
                       "Укажите команду SpecAgent: record, question, status или report.")
    command = argv[0]
    if command == "report":
        print(json.dumps(spec_agent.report(), ensure_ascii=False))
        return 0
    data = read_data()
    if command in ("record", "question"):
        spec_agent.require(set(data) <= {"issue", "version", "attempt", "result"}
                           and {"issue", "version", "result"} <= data.keys(),
                           "Проверьте поля результата SpecAgent.")
        if command == "question":
            spec_agent.require(isinstance(data["result"], dict)
                               and data["result"].get("kind") == "question",
                               "Команда question принимает только вопрос владельцу.")
        row = spec_agent.record_result(
            data["issue"], data["version"], data["result"],
            attempt=data.get("attempt"), now=int(time.time()))
        print(json.dumps({"issue": data["issue"], "kind": row["kind"],
                          "version": row["version"]}, ensure_ascii=False))
        return 0
    spec_agent.require(set(data) == {"issue", "version"},
                       "Проверьте поля запроса состояния SpecAgent.")
    state = spec_agent.status(data["issue"], data["version"])
    print(json.dumps({"issue": data["issue"], "status": state,
                      "report": spec_agent.report()}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except spec_agent.Failure as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        sys.exit(2)
