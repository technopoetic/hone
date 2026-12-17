"""Environment-driven configuration. Missing secrets are a startup error,
not something to discover mid-review."""

from __future__ import annotations

import logging
import os
import tomllib
from dataclasses import dataclass, field
from logging.handlers import RotatingFileHandler
from pathlib import Path

log = logging.getLogger("hone")


class ConfigError(RuntimeError):
    """Raised when required configuration is missing."""


@dataclass(frozen=True)
class Settings:
    llm_api_key: str
    llm_model: str
    # Every forge group is optional: credentials may be all-set or all-unset,
    # and at least one forge must be configured (see load_settings). Bitbucket
    # values are None on deployments that only run GitHub or GitLab.
    bitbucket_email: str | None
    bitbucket_username: str | None  # git-over-HTTPS needs username, not email
    bitbucket_api_key: str | None
    bitbucket_workspace: str | None
    data_dir: Path
    # Tool registry (name -> argv) from repos.toml. A tool with no `command`
    # (value is None) is a builtin resolved in tools.py — see eslint, which
    # must never take its command from repo-supplied config.
    tool_commands: dict[str, tuple[str, ...] | None] = field(default_factory=dict)
    # repo slug -> enabled tool names. A repo with no entry gets no checks —
    # unknown repos default to safe (nothing), not to Mekanik's Python tools.
    repo_checks: dict[str, tuple[str, ...]] = field(default_factory=dict)
    max_turns: int = 15
    # Bitbucket webhook secret, optional at load time — `serve` refuses to
    # start without it, keeping the CLI usable without a webhook secret
    # (same deferred pattern as github_webhook_secret below).
    bitbucket_webhook_secret: str | None = None
    port: int = 8420
    host: str = "127.0.0.1"
    # GitHub support is all-or-nothing-but-optional: both set, or both
    # unset — see load_settings. github_webhook_secret is checked only at
    # serve-time (same deferred pattern as bitbucket_webhook_secret
    # above), so the CLI `review` path works against a GitHub PR with no
    # secret at all.
    github_token: str | None = None
    github_owner: str | None = None
    github_webhook_secret: str | None = None
    # GitLab support, same all-or-nothing-but-optional shape as GitHub.
    # gitlab_url is a normalized http(s) base (trailing slash stripped);
    # self-managed hosts carry a path prefix, so keep the path.
    gitlab_token: str | None = None
    gitlab_url: str | None = None
    gitlab_namespace: str | None = None
    gitlab_webhook_signing_token: str | None = None
    # None = talk to Anthropic's own API directly (the SDK's default).
    # Set to point at any Anthropic-Messages-API-compatible endpoint —
    # Synthetic.new, a self-hosted proxy, etc.
    llm_base_url: str | None = None


def load_settings(env: dict[str, str] | None = None) -> Settings:
    """Build Settings from a mapping (tests inject; production passes None
    to read os.environ). Two distinct error shapes: missing LLM-required
    variables raise ONE aggregated ConfigError naming every gap, while
    per-forge problems (a partial group, no forge at all, a bad
    GITLAB_URL) each raise their own specific ConfigError."""
    source = os.environ if env is None else env

    required = {
        "LLM_API_KEY": source.get("LLM_API_KEY"),
        "LLM_MODEL": source.get("LLM_MODEL"),
    }
    missing = [name for name, value in required.items() if not value]
    if missing:
        raise ConfigError("Missing required env vars: " + ", ".join(missing))

    bitbucket = _forge_group(source, [
        "BITBUCKET_EMAIL", "BITBUCKET_API_KEY", "BITBUCKET_WORKSPACE"])
    github = _forge_group(source, ["GITHUB_TOKEN", "GITHUB_OWNER"])
    gitlab = _forge_group(source, [
        "GITLAB_TOKEN", "GITLAB_URL", "GITLAB_NAMESPACE"])
    if not any(map(all, (bitbucket, github, gitlab))):
        raise ConfigError(
            "no forge configured: set Bitbucket, GitHub, and/or GitLab "
            "credentials")
    gitlab_token, raw_gitlab_url, gitlab_namespace = gitlab
    gitlab_url = (_normalize_gitlab_url(raw_gitlab_url)
                  if raw_gitlab_url else None)

    repo_config_path = Path(source.get("HONE_REPO_CONFIG", "repos.toml"))
    tool_commands, repo_checks = load_repo_config(repo_config_path)

    return Settings(
        llm_api_key=required["LLM_API_KEY"],
        llm_model=required["LLM_MODEL"],
        llm_base_url=source.get("LLM_BASE_URL") or None,
        bitbucket_email=bitbucket[0],
        bitbucket_username=(source.get("BITBUCKET_USERNAME") or bitbucket[0]),
        bitbucket_api_key=bitbucket[1],
        bitbucket_workspace=bitbucket[2],
        data_dir=Path(
            source.get("HONE_DATA_DIR", str(Path.home() / ".local/share/hone"))
        ).expanduser(),
        tool_commands=tool_commands,
        repo_checks=repo_checks,
        max_turns=int(source.get("HONE_MAX_TURNS", "15")),
        bitbucket_webhook_secret=(
            source.get("BITBUCKET_WEBHOOK_SECRET") or None),
        port=int(source.get("HONE_PORT", "8420")),
        host=source.get("HONE_HOST") or "127.0.0.1",
        github_token=github[0],
        github_owner=github[1],
        github_webhook_secret=source.get("GITHUB_WEBHOOK_SECRET") or None,
        gitlab_token=gitlab_token,
        gitlab_url=gitlab_url,
        gitlab_namespace=gitlab_namespace,
        gitlab_webhook_signing_token=(
            source.get("GITLAB_WEBHOOK_SIGNING_TOKEN") or None),
    )


def _forge_group(source, names):
    """One forge's credentials, all-or-nothing at load time.

    Partial config is almost certainly a typo rather than an intentional
    half-setup, so fail fast instead of silently disabling the forge. An
    empty string counts as unset."""
    values = [source.get(name) or None for name in names]
    if any(values) and not all(values):
        joined = ", ".join(names)
        raise ConfigError(
            f"{joined} must be set together (or all left unset to disable "
            "this forge)")
    return values


def _normalize_gitlab_url(raw_url):
    """Validate and normalize GITLAB_URL.

    Builds API/git URLs by concatenation, so a base with userinfo, a query,
    or a fragment would smuggle credentials or break path joins; a missing
    host or non-http(s) scheme is equally unusable. Only the trailing slash
    is stripped — self-managed instances live under a path prefix."""
    from urllib.parse import urlsplit

    url = raw_url.rstrip("/")
    try:
        parsed = urlsplit(url)
        # urlsplit defers port parsing: a non-numeric port (e.g. ":abc")
        # raises ValueError only when .port is accessed. Touch it here,
        # inside the guard, so this except converts it to ConfigError like
        # any other unusable base instead of letting it pass validation.
        port = parsed.port
        valid = (
            parsed.scheme in {"http", "https"}
            and parsed.hostname is not None
            and parsed.username is None
            and parsed.password is None
            and not parsed.query
            and not parsed.fragment
        )
    except ValueError:
        valid = False
    if not valid:
        raise ConfigError(
            "GITLAB_URL must be an http(s) base URL with a host and no "
            "userinfo, query, or fragment")
    return url


def load_repo_config(
    path: Path,
) -> tuple[dict[str, tuple[str, ...] | None], dict[str, tuple[str, ...]]]:
    """Parse repos.toml: a tool registry (name -> argv, or no `command` for
    a builtin) plus per-repo enablement by tool name. A missing file is not
    an error — it means no repo gets any static check, which is the safe
    default (silently running Mekanik's ruff/mypy against an unrelated repo
    would be worse than running nothing)."""
    if not path.is_file():
        return {}, {}

    with path.open("rb") as f:
        data = tomllib.load(f)

    tools: dict[str, tuple[str, ...] | None] = {
        name: tuple(cfg["command"]) if cfg and "command" in cfg else None
        for name, cfg in (data.get("tools") or {}).items()
    }
    repos: dict[str, tuple[str, ...]] = {
        name: tuple(checks) for name, checks in (data.get("repos") or {}).items()
    }

    for repo, checks in repos.items():
        for name in checks:
            if name not in tools:
                log.warning(
                    "repos.toml: repo %r enables unknown tool %r — it will "
                    "error if the agent calls it", repo, name)

    return tools, repos


def resolve_static_checks(settings: Settings, repo: str
                          ) -> dict[str, tuple[str, ...] | None]:
    """The tool-name -> argv mapping for one repo, ready for ToolBox. A
    repo not listed in repos.toml gets no checks."""
    return {name: settings.tool_commands.get(name)
            for name in settings.repo_checks.get(repo, ())}


def configure_logging(data_dir: Path) -> Path:
    """INFO to stderr and to data_dir/logs/hone.log (rotating, 3x1 MB).

    Returns the log file path. Handlers live on the root logger so child
    loggers (hone, httpx, ...) propagate to both sinks by default — no
    per-logger handler wiring needed. Call once at process start."""
    log_dir = data_dir / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / "hone.log"

    console = logging.StreamHandler()
    console.setFormatter(
        logging.Formatter("%(levelname)s %(name)s: %(message)s"))
    file_handler = RotatingFileHandler(
        log_path, maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    file_handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))

    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(console)
    root.addHandler(file_handler)
    return log_path
