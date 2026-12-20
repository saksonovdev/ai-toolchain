FROM python:3.13-slim-bookworm@sha256:f0fa218d5b06f9b9235024fa061cde2cb141f726de52134471053d2d9b5324a3 AS dependencies
WORKDIR /handbook

COPY src/mkdocs/requirements.txt ./
RUN pip install --no-cache-dir --no-deps --only-binary=:all: -r requirements.txt \
    && pip check

FROM dependencies AS build
COPY src/mkdocs/mkdocs.yml src/mkdocs/hooks.py src/mkdocs/
COPY src/mkdocs/overrides/main.html src/mkdocs/overrides/main.html
COPY src/content/ src/content/
RUN mkdocs build --config-file src/mkdocs/mkdocs.yml --strict --site-dir /site

FROM dependencies
# Не фиксируем ревизию пакета: Debian заменяет её при обновлениях безопасности.
RUN apt-get update \
    && apt-get install -y --no-install-recommends 'nginx=1.22.1-*' \
    && rm -rf /var/lib/apt/lists/*
COPY src/mkdocs/nginx.conf /etc/nginx/nginx.conf
COPY --from=build /site/ /srv/handbook/
ENV PYTHONDONTWRITEBYTECODE=1
USER 10001:10001
RUN nginx -e stderr -t
EXPOSE 8000 8080
CMD ["nginx", "-e", "stderr", "-g", "daemon off;"]
