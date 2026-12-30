"""Container images named in Dockerfiles and Compose files. The images are not opened."""
from __future__ import annotations

import re
from typing import Any, Optional

from stackbom.files import Project, UnreadableFile, join, scrub, table, text_or_none
from stackbom.models import Component, Result, ScanInput, Source

DOCKER_HUB = {"docker.io", "index.docker.io", "registry-1.docker.io", "registry.hub.docker.com"}
PUBLIC_HOSTS = {"ghcr.io", "gcr.io", "quay.io", "mcr.microsoft.com", "public.ecr.aws", "registry.k8s.io", "k8s.gcr.io", "registry.access.redhat.com"}
COMPOSE = re.compile(r"(docker-)?compose([._-][\w.-]+)?\.ya?ml", re.I)
IMAGE = re.compile(r"(?P<name>[\w.-]+(?::\d+(?=/))?(?:/[\w.-]+)*?)(?::(?P<tag>[\w][\w.-]*))?(?:@(?P<digest>\w+:[0-9a-fA-F]+))?", re.A)
UNKNOWN = "The image name is only known when this runs, so it is not listed."


def is_dockerfile(name: str) -> bool:
    lower = name.lower()
    return (lower in ("dockerfile", "containerfile") or lower.startswith(("dockerfile.", "containerfile.")) or lower.endswith((".dockerfile", ".containerfile"))) \
        and not lower.endswith(".dockerignore")


class DockerParser:
    ecosystem = "docker"
    label = "Docker"

    def __init__(self, project: Project):
        self.project = project

    def parse(self, folder: str, files: set[str]) -> Result:
        result = Result()
        for name in sorted(files):
            path = join(folder, name)
            try:
                if is_dockerfile(name):
                    self._dockerfile(result, path)
                elif COMPOSE.fullmatch(name):
                    self._compose(result, path)
            except UnreadableFile as error:
                result.warn(path, str(error))
        return result

    def _dockerfile(self, result: Result, path: str) -> None:
        values: dict[str, str] = {}
        stages: dict[str, int] = {}
        images: list[tuple[str, int, Optional[int]]] = []  # image, line, and the stage it was used for
        based_on: dict[int, int] = {}
        stage = -1
        for number, line in _instructions(self.project.text(path)):
            word, _, rest = line.partition(" ")
            word = word.upper()
            if word == "ARG" and stage < 0:  # only these can be used in FROM
                name, given, value = rest.strip().partition("=")
                if given:
                    values[name.strip()] = value.strip().strip("\"'")
            elif word == "FROM":
                parts = [p for p in rest.split() if not p.startswith("--")]
                if not parts:
                    continue
                stage += 1
                base = _fill_in(parts[0], values).lower()  # a step can be chosen by a value: FROM builder-${DEVICE}
                if base in stages:
                    based_on[stage] = stages[base]
                elif base != "scratch":
                    images.append((parts[0], number, stage))
                if len(parts) >= 3 and parts[1].upper() == "AS":
                    stages[parts[2].lower()] = stage
            elif word in ("COPY", "ADD"):
                source = re.search(r"(?:^|\s)--from=(\S+)", rest)
                if source and not source[1].isdigit() and _fill_in(source[1], values).lower() not in stages:
                    images.append((source[1], number, None))
        final = {stage}
        while stage in based_on:
            stage = based_on[stage]
            final.add(stage)
        for image, number, used_for in images:
            self._add(result, path, number, image, values, "runtime" if used_for in final else "build")
        if images:
            result.inputs.add(ScanInput(path, "docker", "Dockerfile", False))

    def _compose(self, result: Result, path: str) -> None:
        text = self.project.text(path)
        found = False
        for document in self.project.yaml_documents(path):
            for service in table(document.get("services")).values():
                service = {**table(table(service).get("<<")), **table(service)}
                image = text_or_none(service.get("image"))
                if not image or service.get("build"):  # with "build", this only names the project's own image
                    continue
                found = True
                line = re.search(rf"(?m)^\s*image\s*:\s*[\"']?{re.escape(image)}[\"']?\s*(?:#.*)?$", text)
                self._add(result, path, text.count("\n", 0, line.start() + len(line[0]) - len(line[0].lstrip())) + 1 if line else 0, image, {}, "runtime")
        if found:
            result.inputs.add(ScanInput(path, "docker", "Compose file", False))

    def _add(self, result: Result, path: str, line: int, image: str, values: dict[str, str], scope: str) -> None:
        full = _fill_in(image, values)
        name_part = full.partition("@")[0]
        cut = name_part.rfind(":") if name_part.rfind(":") > name_part.rfind("/") else len(name_part)
        if "$" in name_part[:cut]:
            result.warn(path, UNKNOWN)
            return
        # An unknown tag is the same as no tag, but what was written is kept.
        match = IMAGE.fullmatch(full if "$" not in full else name_part[:cut])
        if not match:
            result.warn(path, UNKNOWN)
            return
        first, slash, rest = match["name"].partition("/")
        host = first.lower() if slash and ("." in first or ":" in first or first == "localhost") else ""
        name = rest if host in DOCKER_HUB else match["name"]
        if name.startswith("library/"):
            name = name[8:]
        tag, digest = match["tag"], match["digest"]
        known = tag if tag and tag != "latest" else digest
        result.add(Component("docker", name, known, True, scope, "high" if digest else "low" if known else "unknown",
                             origin="registry" if not host or host in DOCKER_HUB | PUBLIC_HOSTS else "private",
                             specs={scrub(image)} if "$" in image or digest or not known else set(), sources={Source(path, line)}))


def _instructions(text: str) -> list[tuple[int, str]]:
    """Each instruction with the line it starts on. A line ending in \\ goes on in the next one."""
    found: list[tuple[int, str]] = []
    parts: list[str] = []
    start = 0
    for number, line in enumerate(text.splitlines(), 1):
        if line.lstrip().startswith("#") or parts and not line.strip():
            continue
        if not parts:
            start = number
        more = line.rstrip().endswith(("\\", "`"))
        parts.append(line.strip().rstrip("\\`").strip() if more else line.strip())
        if not more:
            found.append((start, " ".join(parts)))
            parts = []
    return found + ([(start, " ".join(parts))] if parts else [])


def _fill_in(text: str, values: dict[str, str]) -> str:
    def value(match: re.Match[str]) -> str:
        name = match[1] or match[3]
        return values.get(name) or match[2] or match[0]
    for _ in range(5):  # a default can use another value
        filled = re.sub(r"\$\{(\w+)(?::?-([^}]*))?\}|\$(\w+)", value, text)
        if filled == text or len(filled) > 2000:
            break
        text = filled
    return text
