"""Маршрут HTTPS к API интеграций. Настройки берём только из окружения."""

from contextlib import closing, contextmanager
import http.client
import os
from urllib.parse import urlsplit
from urllib.request import proxy_bypass_environment

from local_config import Failure


def setting(name):
    return os.environ.get(name) or os.environ.get(name.lower())


def proxy_address(host):
    bypass = setting("NO_PROXY")
    if bypass and proxy_bypass_environment(host + ":443", {"no": bypass.strip()}):
        return None
    raw = setting("HTTPS_PROXY") or setting("HTTP_PROXY")
    if not raw:
        return None
    try:
        proxy = urlsplit(raw)
        if (proxy.scheme == "http" and proxy.hostname and proxy.username is None
                and proxy.path in ("", "/") and not proxy.query and not proxy.fragment
                and not proxy.netloc.endswith(":") and proxy.port != 0
                and not any(ord(c) <= 32 or ord(c) == 127 for c in raw)):
            return proxy.hostname, proxy.port or 80
    except ValueError:
        pass
    raise Failure("Проверьте HTTPS_PROXY и HTTP_PROXY: нужен http://host:port без логина и пароля.")


@contextmanager
def connection(host, *, context=None):
    proxy = proxy_address(host)
    options = {"context": context} if context is not None else {}
    try:
        with closing(http.client.HTTPSConnection(*(proxy or (host,)), timeout=15, **options)) as conn:
            if proxy:
                conn.set_tunnel(host, 443)
            yield conn
    except (OSError, http.client.HTTPException) as exc:
        if proxy:
            failure = Failure("Проверьте HTTPS_PROXY, HTTP_PROXY и доступ к API.")
            failure.transport_error = exc
            raise failure from None
        raise
