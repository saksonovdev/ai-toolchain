"""API одной роли и одной проверенной цели. Ссылки GitHub не исполняем."""

import re
from urllib.parse import parse_qsl, quote, unquote

from local_config import Failure


LINK = re.compile(r'<https://api\.github\.com(/[^<>#\s]+)>;\s*rel="(next|prev|first|last)"')
RATE_TEXT = re.compile(r"rate limit|RATE_LIMITED", re.I)
INCOMPLETE = "Неполная выдача GitHub. Проверьте страницы и повторите чтение."
_MISSING = object()


class Forbidden(Failure):
    """Явный отказ операции без признаков ограничения частоты."""


class Rejected(Failure):
    """GitHub явно отклонил POST с HTTP 422."""


class TemporaryFailure(Failure):
    """Срок для следующего чтения. Повтор записи требует отдельной сверки."""

    def __init__(self, message, until=0):
        super().__init__(message)
        self.until = until
        self.role = None


class RateLimited(TemporaryFailure):
    """Готовая диагностика лимита без тела ответа и учётных данных."""


class PrivacyViolation(Failure):
    """Явное нарушение приватности Apps отменяет подтверждение аудита."""


def query_fields(query):
    # В Python 3.9 строгий parse_qsl отклоняет даже отсутствие параметров.
    if query == "":
        return {}
    try:
        pairs = parse_qsl(query, keep_blank_values=True, strict_parsing=True, errors="strict")
    except ValueError:
        raise Failure(INCOMPLETE) from None
    if len(dict(pairs)) != len(pairs):
        raise Failure(INCOMPLETE)
    return dict(pairs)


def pagination(link, endpoints, filters, page, last, *, issues=False, cursor_mode=False):
    if link is None:
        if page != 1:
            raise Failure(INCOMPLETE)
        return False, None, None
    relations = {}
    cursors = {}
    for item in link.split(","):
        match = LINK.fullmatch(item.strip())
        if not match or match[2] in relations:
            raise Failure(INCOMPLETE)
        path, _, query = match[1].partition("?")
        fields = query_fields(query)
        number = fields.pop("page", "")
        if issues:
            fields.setdefault("per_page", "30")
            key = {"next": "after", "prev": "before"}.get(match[2])
            if key in fields:
                cursor = fields.pop(key)
                if not re.fullmatch(r"[A-Za-z0-9_+/-]{1,1024}={0,2}", cursor):
                    raise Failure(INCOMPLETE)
                cursors[match[2]] = cursor
        if path not in endpoints or fields != filters or not re.fullmatch("[1-9][0-9]{0,5}", number):
            raise Failure(INCOMPLETE)
        relations[match[2]] = int(number)

    if "last" in relations:
        if relations["last"] <= page or last is not None and last != relations["last"]:
            raise Failure(INCOMPLETE)
        last = relations["last"]
    more = "next" in relations
    if page == 1 and (not more or "first" in relations or "prev" in relations):
        raise Failure(INCOMPLETE)
    if page > 1 and (relations.get("prev") != page - 1 or relations.get("first", 1) != 1):
        raise Failure(INCOMPLETE)
    if (more and relations["next"] != page + 1) or (last is not None and more != (page < last)):
        raise Failure(INCOMPLETE)
    if cursors and cursors.keys() != relations.keys():
        raise Failure(INCOMPLETE)
    if page > 1 and bool(cursors) != cursor_mode:
        raise Failure(INCOMPLETE)
    return more, last, cursors.get("next")


class API:
    def __init__(self, record, client, token, *, approvers=_MISSING, write_guard=None,
                 budget_base=None, budget_role=None):
        from gh_approvers import validate

        self.repo = record["repo"]
        self.repo_id = record["repo_id"]
        self.owner_id = record["owner_id"]
        self.bots = record["bots"]
        self.approvers = [] if approvers is _MISSING else approvers
        validate(self.approvers, self.owner_id, self.bots)
        self.review_app_id = int(record["app_ids"]["code-review"])
        self.token = token
        self._client = client
        self.write_guard = write_guard
        self.budget_base = budget_base
        self.budget_role = budget_role

    def _request(self, method, path, payload=None, expected=200, *, page=False):
        endpoint = path.partition("?")[0]
        prefix = f"/repos/{self.repo}"
        if (not self.token or self.token in path or not path.isascii() or "#" in path
                or any(ord(char) <= 32 or ord(char) == 127 for char in path)
                or not (endpoint == "/graphql" or endpoint == prefix or endpoint.startswith(prefix + "/"))
                or "\\" in unquote(endpoint) or any(p in (".", "..") for p in unquote(endpoint).split("/"))):
            raise Failure("Проверьте роль и путь запроса к выбранному репозиторию.")
        write = method != "GET" and (
            endpoint != "/graphql" or payload["query"].lstrip().startswith("mutation"))
        budget_method = getattr(type(self._client), "budget_scope", None) if self._client else None
        budget = getattr(self._client, "budget", None) if callable(budget_method) else None
        scope = reservation = None
        if callable(budget_method) and budget is not None:
            if not self.budget_base:
                raise Failure("Не указана область бюджета запросов GitHub.")
            scope = self._client.budget_scope(self.budget_base, path)
            reservation = self._client.reserve_budget(scope, role=self.budget_role)
        try:
            if write and self.write_guard:
                self.write_guard()
            if write and getattr(self, "before_write", None):
                self.before_write()
            if callable(budget_method) and budget is not None:
                return self._client.call("Запрос GitHub", method, path, self.token,
                                         expected=expected, payload=payload, page=page,
                                         scope=scope, reservation=reservation, role=self.budget_role)
            return self._client.call("Запрос GitHub", method, path, self.token,
                                     expected=expected, payload=payload, page=page)
        except BaseException:
            if reservation is not None and callable(budget_method):
                self._client.release_budget(reservation)
            raise

    def get(self, path):
        return self.send("GET", path, None)

    def record_graphql_limit(self):
        budget_method = getattr(type(self._client), "budget_scope", None) if self._client else None
        if not callable(budget_method) or not self.budget_base or getattr(self._client, "budget", None) is None:
            return
        import time

        scope = self._client.budget_scope(self.budget_base, "/graphql")
        now = int(time.time())
        meta = getattr(self._client, "last_meta", None)
        reset = meta.get("reset") if isinstance(meta, dict) and type(meta.get("reset")) is int else 0
        self._client.record_budget_restriction(scope, max(reset, now + 60), role=self.budget_role)

    def send(self, method, path, payload, expected=200):
        response = self._request(method, path, payload, expected)
        if path.partition("?")[0] == "/graphql":
            if isinstance(response, dict) and isinstance(payload, dict) and "errors" in response:
                errors = response["errors"]
                if (isinstance(errors, list) and any(
                        isinstance(e, dict) and (
                            e.get("type") == "RATE_LIMITED"
                            or RATE_TEXT.search(str(e.get("message", ""))) is not None)
                        for e in errors)):
                    self.record_graphql_limit()
            if isinstance(response, dict) and isinstance(payload, dict) and "errors" in response:
                errors = response["errors"]
                if (payload.get("query", "").startswith("\nmutation(")
                        and response.get("data") == {"requestReviewsByLogin": None}
                        and isinstance(errors, list) and errors
                        and all(isinstance(e, dict) and e.get("path") == ["requestReviewsByLogin"]
                                and e.get("type") in ("FORBIDDEN", "UNPROCESSABLE", "NOT_FOUND")
                                for e in errors)):
                    raise Forbidden("GitHub отклонил запрос ревью.")
            if (not isinstance(response, dict) or "errors" in response
                    or not isinstance(response.get("data"), dict) or not response["data"]):
                raise Failure("Ошибка GraphQL. Проверьте права и полноту данных.")
        return response

    def pages(self, path):
        endpoint, _, query = path.partition("?")
        filters = query_fields(query)
        if "page" in filters or not re.fullmatch(r"[1-9][0-9]?|100", filters.get("per_page", "30")):
            raise Failure(INCOMPLETE)
        endpoints = {endpoint, endpoint.replace(f"/repos/{self.repo}", f"/repositories/{self.repo_id}", 1)}
        issues = endpoint == f"/repos/{self.repo}/issues"
        if issues:
            if {"after", "before"} & filters.keys():
                raise Failure(INCOMPLETE)
            filters.setdefault("per_page", "30")
        results = []
        last = None
        cursors = set()
        ids = set()
        request = path
        for number in range(1, 1001):
            batch, link = self._request("GET", request, page=True)
            if not isinstance(batch, list) or any(not isinstance(row, dict) for row in batch):
                raise Failure(INCOMPLETE)
            more, last, cursor = pagination(link, endpoints, filters, number, last,
                                            issues=issues, cursor_mode=bool(cursors))
            if not batch and (more or number > 1):
                raise Failure(INCOMPLETE)
            if cursor or cursors:
                size = int(filters["per_page"])
                if len(batch) > size or (more and len(batch) != size):
                    raise Failure(INCOMPLETE)
                for row in batch:
                    item = row.get("id")
                    if type(item) is not int or item <= 0 or item in ids:
                        raise Failure(INCOMPLETE)
                    ids.add(item)
            results.extend(batch)
            if not more:
                return results
            request = path + ("&" if query else "?") + f"page={number + 1}"
            if cursor:
                if cursor in cursors:
                    raise Failure(INCOMPLETE)
                cursors.add(cursor)
                request += "&after=" + quote(cursor, safe="")
        raise Failure(INCOMPLETE)
