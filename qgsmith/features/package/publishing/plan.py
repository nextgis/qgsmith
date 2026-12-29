# SPDX-License-Identifier: GPL-2.0-or-later

import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from qgsmith.features.project.context import ProjectContext

from ..validation.check import Artifact


@dataclass(frozen=True)
class Target:
    name: str
    provider: str
    repository: str
    tag: str
    title: str
    server: str = ""
    package: str = ""

    @property
    def destination(self) -> tuple[str, ...]:
        return (
            self.provider,
            self.server,
            self.repository,
            self.package,
            self.tag,
        )

    def describe(self) -> str:
        parts = (
            self.provider,
            self.server,
            self.repository,
            self.package,
            self.tag,
        )
        return f"{self.name}: " + " ".join(filter(None, parts))


def _target(
    name: str, config: dict, project: ProjectContext, artifact: Artifact
) -> Target:
    if not isinstance(config, dict) or not all(
        isinstance(v, str) and v.strip() and v.isprintable()
        for v in config.values()
    ):
        raise ValueError(f"Invalid settings for {name}")
    provider = config.get("provider")
    options = {
        "github": {"repository", "tag", "title"},
        "gitlab": {"repository", "tag", "title"},
        "forgejo": {"repository", "server", "tag", "title"},
        "repka": {"repository", "server", "package"},
        "qgis": set(),
    }
    if (
        not provider
        or provider not in options
        or set(config) - options[provider] - {"provider"}
    ):
        raise ValueError(f"Unknown provider or options for {name}")
    repo = config.get("repository", "")
    default_tag = "v{version}" if provider == "forgejo" else "{version}"
    tag = config.get("tag", default_tag).replace("{version}", artifact.version)
    title = config.get("title", "v{version}").replace(
        "{version}", artifact.version
    )
    if (
        not re.fullmatch(r"[\w][\w.+!-]*", tag)
        or ".." in tag
        or "{" in title
        or "}" in title
    ):
        raise ValueError(f"Invalid release tag or title for {name}")
    if provider == "qgis":
        return Target(
            name,
            provider,
            "plugins.qgis.org",
            tag,
            title,
            package=artifact.package,
        )
    if provider == "repka":
        server = config.get("server", "https://rm.nextgis.com").rstrip("/")
        if not repo or not re.fullmatch(r"https://[\w.-]+(:\d+)?", server):
            raise ValueError(
                f"Expected a Repka repository and HTTPS server for {name}"
            )
        return Target(
            name,
            provider,
            repo,
            tag,
            title,
            server,
            config.get("package", artifact.package),
        )
    if provider == "github" and not repo:
        url = urlsplit(
            project.project_settings.get("urls", {}).get("Repository", "")
        )
        if url.hostname == "github.com":
            repo = url.path.strip("/").removesuffix(".git")
    if not re.fullmatch(r"[\w][\w.-]*(/[\w][\w.-]*)+", repo) or (
        provider in ("github", "forgejo") and repo.count("/") != 1
    ):
        raise ValueError(f"Invalid repository for {name}")
    if provider == "forgejo":
        server = config.get("server", "").rstrip("/").lower()
        if not re.fullmatch(r"https://[a-z0-9][a-z0-9.-]*(?::\d+)?", server):
            raise ValueError(f"Expected a Forgejo HTTPS server for {name}")
        if title.startswith("-"):
            raise ValueError("Invalid Forgejo title")
        return Target(name, provider, repo, tag, title, server)
    if provider == "gitlab":
        host, _, path = repo.partition("/")
        if "." not in host:
            repo = f"gitlab.com/{repo}"
        elif "/" not in path:
            raise ValueError("Expected GitLab HOST/GROUP/PROJECT")
    return Target(name, provider, repo, tag, title)


def plan(
    project: ProjectContext,
    artifact: Artifact,
    names: list[str],
    all_targets: bool,
) -> list[Target]:
    settings = project.qgsmith_settings.get("publish", {})
    if not isinstance(settings, dict) or not settings:
        raise ValueError("Configure [tool.qgsmith.publish.<name>] first")
    if bool(names) == all_targets:
        raise ValueError("Select --target or --all")
    result = []
    seen = set()
    for name in settings if all_targets else names:
        if name not in settings:
            raise ValueError(f"Unknown publication target: {name}")
        target = _target(name, settings[name], project, artifact)
        key = target.destination
        if key in seen:
            raise ValueError(f"Duplicate publication destination: {name}")
        seen.add(key)
        result.append(target)
    return result
