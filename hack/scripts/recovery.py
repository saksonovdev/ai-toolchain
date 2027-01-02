"""Ожидание следующего чтения без повторной отправки запросов записи."""

import sys
import time

from agent_workflows import save
from gh_api import RateLimited, TemporaryFailure
from gh_issues import require
from local_config import Store


def check(name, read):
    require(name in ("scheduler", "main", "issues", "retry", "maintenance", "maintenance-retry"),
            "Неизвестная проверка.")
    store = Store("availability-" + name)
    with store.locked() as lock:
        state, previous = store.snapshot()
        if state is None:
            state = {"errors": 0, "until": 0}
        require(set(state) == {"errors", "until"}
                and all(type(v) is int and v >= 0 for v in state.values())
                and bool(state["errors"]) == bool(state["until"]),
                "Сверьте состояние ожидания.")
        if time.time() < state["until"]:
            return dict(state, status="waiting")
        try:
            result = read()
        except TemporaryFailure as exc:
            errors = state["errors"] + 1
            delay = (900, 1800, 3600)[min(errors, 3) - 1]
            now = int(time.time())
            if isinstance(exc, RateLimited) and exc.until > now:
                # Подтверждённый лимит GitHub: не откладываем сверку на 15 минут.
                until = exc.until
            else:
                until = max(now + delay, exc.until)
            save(store, lock, previous, {"errors": errors, "until": until})
            if errors == 3:
                print(f"{name}: сервис недоступен после трёх ошибок.", file=sys.stderr)
            return {"status": "waiting", "errors": errors, "until": until}
        if state["errors"]:
            save(store, lock, previous, {"errors": 0, "until": 0})
            print(f"{name}: доступ восстановлен.", file=sys.stderr)
        return result
