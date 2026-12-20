import logging

from mkdocs.structure.files import File


SOURCE_LINKS = {
    "INDEX.md": {"../../README.md": "README.md"},
    "quality/hooks/README.md": {
        "../../../../.pre-commit-config.yaml": ".pre-commit-config.yaml",
        "../../../../.tasks/gitleaks.yml": ".tasks/gitleaks.yml",
    },
}
SKILL = "practical/mcp-skills/examples/mcp-label-check/SKILL.md"
DOCKER_EXAMPLE = "examples/hello/"

# Меню охватывает всю книгу, кнопки перехода — только основной маршрут.
READING_ORDER = (
    "README.md",
    "INDEX.md",
    "foundation/platform/README.md",
    "foundation/security/README.md",
    "foundation/cli-tools/README.md",
    "workbench/opencode/README.md",
    "workbench/project-instructions/README.md",
    "workbench/first-change/README.md",
    "quality/taskfile/README.md",
    "quality/README.md",
)


def on_nav(nav, *, config, files):
    pages = {page.file.src_uri: page for page in nav.pages}
    for page in nav.pages:
        page.previous_page = page.next_page = None
    previous = None
    for path in READING_ORDER:
        page = pages.get(path)
        if page is None:
            logging.getLogger("mkdocs").warning("Нет главы основного маршрута: %s", path)
            continue
        page.previous_page = previous
        if previous is not None:
            previous.next_page = page
        previous = page
    return nav


class Download(File):
    def is_documentation_page(self):
        return False


def on_files(files, config):
    skill = files.get_file_from_path(SKILL)
    if skill is not None:
        files.remove(skill)
        files.append(Download.generated(config, SKILL, content=skill.content_bytes))

    # У каталога учебного примера нет README: покажите список его файлов.
    files.append(
        File.generated(
            config,
            f"quality/docker/{DOCKER_EXAMPLE}index.html",
            content="""<!doctype html>
<html lang="ru">
<meta charset="utf-8">
<title>Файлы примера Docker</title>
<h1>Файлы примера Docker</h1>
<ul>
  <li><a href=".dockerignore">.dockerignore</a></li>
  <li><a href="Dockerfile">Dockerfile</a></li>
  <li><a href="hello.sh">hello.sh</a></li>
</ul>
<p><a href="../../">К главе о Docker</a></p>
</html>
""",
        )
    )
    return files


def on_page_markdown(markdown, *, page, config, files):
    for relative, source in SOURCE_LINKS.get(page.file.src_uri, {}).items():
        markdown = markdown.replace(
            f"]({relative})", f"]({config.repo_url}/blob/main/{source})"
        )
    if page.file.src_uri == "quality/docker/README.md":
        markdown = markdown.replace(f"]({DOCKER_EXAMPLE})", f"]({DOCKER_EXAMPLE}index.html)")
    return markdown
