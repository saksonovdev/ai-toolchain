"""API одной роли и одной проверенной цели. Ссылки GitHub не исполняем."""

import re
from urllib.parse import parse_qsl, unquote

from local_config import Failure


LINK = re.compile(r'<https://api\.github\.com(/[^<>#\s]+)>;\s*rel="(next|prev|first|last)"')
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


class RateLimited(TemporaryFailure):
    """Готовая диагностика лимита без тела ответа и учётных данных."""


def query_fields(query):
    try:
        pairs = parse_qsl(query, keep_blank_values=True, strict_parsing=True, errors="strict")
    except ValueError:
        raise Failure(INCOMPLETE) from None
    if len(dict(pairs)) != len(pairs):
        raise Failure(INCOMPLETE)
    return dict(pairs)


def pagination(link, endpoints, filters, page, last):
    if link is None:
        if page != 1:
            raise Failure(INCOMPLETE)
        return False, None
    relations = {}
    for item in link.split(","):
        match = LINK.fullmatch(item.strip())
        if not match or match[2] in relations:
            raise Failure(INCOMPLETE)
        path, _, query = match[1].partition("?")
        fields = query_fields(query)
        number = fields.pop("page", "")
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
    return more, last


class API:
    def __init__(self, record, client, token, *, approvers=_MISSING):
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

    def _request(self, method, path, payload=None, expected=200, *, page=False):
        endpoint = path.partition("?")[0]
        prefix = f"/repos/{self.repo}"
        if (not self.token or self.token in path or not path.isascii() or "#" in path
                or any(ord(char) <= 32 or ord(char) == 127 for char in path)
                or not (endpoint == "/graphql" or endpoint == prefix or endpoint.startswith(prefix + "/"))
                or "\\" in unquote(endpoint) or any(p in (".", "..") for p in unquote(endpoint).split("/"))):
            raise Failure("Проверьте роль и путь запроса к выбранному репозиторию.")
        if getattr(self, "before_write", None) and method != "GET" and (
                endpoint != "/graphql" or payload["query"].lstrip().startswith("mutation")):
            self.before_write()
        return self._client.call("Запрос GitHub", method, path, self.token,
                                 expected=expected, payload=payload, page=page)

    def get(self, path):
        return self.send("GET", path, None)

    def send(self, method, path, payload, expected=200):
        response = self._request(method, path, payload, expected)
        if path.partition("?")[0] == "/graphql":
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
        results = []
        last = None
        for number in range(1, 1001):
            suffix = ("&" if query else "?") + f"page={number}"
            batch, link = self._request("GET", path if number == 1 else path + suffix, page=True)
            if not isinstance(batch, list) or any(not isinstance(row, dict) for row in batch):
                raise Failure(INCOMPLETE)
            more, last = pagination(link, endpoints, filters, number, last)
            if not batch and (more or number > 1):
                raise Failure(INCOMPLETE)
            results.extend(batch)
            if not more:
                return results
        raise Failure(INCOMPLETE)
