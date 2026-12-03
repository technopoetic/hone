# GitLab Forge Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add full GitLab merge-request review and webhook support while making Bitbucket, GitHub, and GitLab independently optional.

**Architecture:** Keep the existing structural `Forge` protocol and explicit per-forge wiring. Add a thin GitLab REST client, a GitLab mirror subtree with merge-request ref fetching, and a Standard Webhooks authenticated route; centralize only the serve-secret gate shared by CLI startup and the server.

**Tech Stack:** Python 3.12+, `httpx`, FastAPI, pytest, `uv`, local git mirrors/worktrees, GitHub/Bitbucket HMAC-SHA256, GitLab Standard Webhooks HMAC-SHA256.

**Spec:** `docs/prds/2026-11-21-gitlab-forge-design.md`

## Global Constraints

- One GitLab instance and one pinned webhook namespace per deployment; descendants of that namespace are allowed.
- `hone serve` accepts GitLab signing tokens only on GitLab 19.1+; never accept legacy `X-Gitlab-Token` as authentication.
- `hone review` works for each configured forge without any other forge's credentials; at least one complete forge group is required.
- Do not add compatibility aliases for `HONE_WEBHOOK_SECRET` or `/webhook`; the final names are `BITBUCKET_WEBHOOK_SECRET` and `/webhook/bitbucket`.
- Tokens travel only in API headers or per-command `http.extraHeader`, never in remote URLs or git config.
- Do not change the literal command gate, author-ID gate, hone-marker suppression, dry-run gate, marker protocol, or delta-review behavior.
- Tests remain offline: `uv run pytest`. Baseline before changes: **132 passed**.
- No new dependencies are required.
- Do not delete any existing file or unrelated user data. Existing untracked `.firecrawl/`, `docs/live_review.md`, and `docs/writeup-reviews-that-never-converge.md` are not part of this work.
- Richard's repository rule overrides every commit step below: request explicit confirmation immediately before each `git add`/`git commit`; do not treat plan approval as authorization for implementation commits.

## Review Focus

- A `GITLAB_URL` containing userinfo, query, or fragment data could leak credentials into clone remotes or corrupt API paths; Task 1 rejects those forms with a `ConfigError` test.
- A namespace lookalike such as `engineering-other` must not pass the `engineering` webhook pin; Task 6 tests exact path-component boundaries.
- A payload-derived workspace or repo containing `..` must not escape `HONE_DATA_DIR/*/mirrors`; Task 4 confirms `GitError` before any clone/fetch.
- An added source line whose content begins `++` produces a patch line beginning `+++` and must still count as an addition; Task 3 distinguishes file headers from content.
- Non-ASCII or malformed GitLab signing headers and malformed `whsec_` key material must produce 403 rather than a 500; Task 6 exercises the HTTP boundary with server exceptions disabled.

---

### Task 1: Optional Forge Configuration and GitLab Settings

**Files:**
- Modify: `src/hone/config.py:20-103`
- Test: `tests/test_config.py:31-157`

**Interfaces:**
- Consumes: environment mappings and the existing `Settings`/`ConfigError` types.
- Produces: `Settings.gitlab_token`, `gitlab_url`, `gitlab_namespace`, and `gitlab_webhook_signing_token`; optional Bitbucket fields; the three-forge `load_settings(env)` gate. The legacy `webhook_secret` name remains temporarily so this task does not break server call sites; Task 2 removes it.

- [ ] **Step 1: Add failing configuration fixtures and tests**

Keep `FULL_ENV` as the valid Bitbucket fixture, add the two other complete fixtures, and add these tests. Update `test_missing_required_lists_every_gap` to expect only LLM variables for an empty mapping and add a separate LLM-only no-forge test.

```python
GITHUB_ENV = {
    "LLM_API_KEY": "sk-test",
    "LLM_MODEL": "claude-sonnet-5-5",
    "GITHUB_TOKEN": "gh-token",
    "GITHUB_OWNER": "octo-org",
}
GITLAB_ENV = {
    "LLM_API_KEY": "sk-test",
    "LLM_MODEL": "claude-sonnet-5-5",
    "GITLAB_TOKEN": "gl-token",
    "GITLAB_URL": "https://git.example.com/gitlab/",
    "GITLAB_NAMESPACE": "engineering/platform",
    "GITLAB_WEBHOOK_SIGNING_TOKEN": "whsec_c2VjcmV0",
}

@pytest.mark.parametrize("env", [GITHUB_ENV, GITLAB_ENV])
def test_single_non_bitbucket_forge_loads(env, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    settings = load_settings(env)
    assert settings.bitbucket_email is None
    assert settings.bitbucket_api_key is None
    assert settings.bitbucket_workspace is None


def test_gitlab_settings_and_url_normalization(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    settings = load_settings(GITLAB_ENV)
    assert settings.gitlab_token == "gl-token"
    assert settings.gitlab_url == "https://git.example.com/gitlab"
    assert settings.gitlab_namespace == "engineering/platform"
    assert settings.gitlab_webhook_signing_token == "whsec_c2VjcmV0"


def test_no_forge_is_a_config_error():
    with pytest.raises(ConfigError, match="no forge configured"):
        load_settings({"LLM_API_KEY": "sk", "LLM_MODEL": "m"})


@pytest.mark.parametrize("partial", [
    {"BITBUCKET_EMAIL": "rich@example.com"},
    {"BITBUCKET_API_KEY": "bb", "BITBUCKET_WORKSPACE": "ws"},
    {"GITHUB_TOKEN": "gh"},
    {"GITLAB_TOKEN": "gl", "GITLAB_URL": "https://gitlab.com"},
    {"GITLAB_NAMESPACE": "engineering"},
])
def test_partial_forge_group_is_a_config_error(partial):
    with pytest.raises(ConfigError, match="set together"):
        load_settings({"LLM_API_KEY": "sk", "LLM_MODEL": "m", **partial})


@pytest.mark.parametrize("url", [
    "ftp://git.example.com",
    "https:///missing-host",
    "https://user:secret@git.example.com",
    "https://git.example.com?x=1",
    "https://git.example.com#fragment",
])
def test_gitlab_url_rejects_credentials_and_malformed_bases(url):
    with pytest.raises(ConfigError, match="GITLAB_URL"):
        load_settings({**GITLAB_ENV, "GITLAB_URL": url})
```

- [ ] **Step 2: Run the new tests and confirm the expected failures**

Run: `uv run pytest tests/test_config.py -q`

Expected: failures because Bitbucket is still mandatory, there are no GitLab fields, and URL validation does not exist.

- [ ] **Step 3: Make Bitbucket fields optional and add GitLab fields**

In `Settings`, retain field order for existing keyword fixtures but change the four Bitbucket credential types (`bitbucket_email`, `bitbucket_username`, `bitbucket_api_key`, and `bitbucket_workspace`) to `str | None`. Leave `data_dir` and the existing optional fields intact for this task. Append:

```python
    gitlab_token: str | None = None
    gitlab_url: str | None = None
    gitlab_namespace: str | None = None
    gitlab_webhook_signing_token: str | None = None
```

Do not rename `webhook_secret` yet.

- [ ] **Step 4: Replace the mandatory env gate with per-forge groups**

Use a small `_forge_group` helper in `config.py`, called after the two LLM required values pass:

```python
def _forge_group(source, names):
    values = [source.get(name) or None for name in names]
    if any(values) and not all(values):
        joined = ", ".join(names)
        raise ConfigError(
            f"{joined} must be set together (or all left unset to disable "
            "this forge)")
    return values


def _normalize_gitlab_url(raw_url):
    from urllib.parse import urlsplit

    url = raw_url.rstrip("/")
    try:
        parsed = urlsplit(url)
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
```

Required LLM handling becomes:

```python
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
```

Populate the return value with the extracted values:

```python
        bitbucket_email=bitbucket[0],
        bitbucket_username=(source.get("BITBUCKET_USERNAME") or bitbucket[0]),
        bitbucket_api_key=bitbucket[1],
        bitbucket_workspace=bitbucket[2],
        github_token=github[0],
        github_owner=github[1],
        gitlab_token=gitlab_token,
        gitlab_url=gitlab_url,
        gitlab_namespace=gitlab_namespace,
        gitlab_webhook_signing_token=(
            source.get("GITLAB_WEBHOOK_SIGNING_TOKEN") or None),
```

Retain `webhook_secret=source.get("HONE_WEBHOOK_SECRET") or None` until Task 2. Update existing config tests to stop expecting `BITBUCKET_*` in the empty-env LLM error.

- [ ] **Step 5: Run the configuration tests and full suite**

Run: `uv run pytest tests/test_config.py -q && uv run pytest -q`

Expected: all configuration tests and all existing tests pass. Existing CLI/server behavior is preserved by the temporary Bitbucket secret name.

- [ ] **Step 6: Commit after explicit confirmation**

```bash
git add src/hone/config.py tests/test_config.py
git commit -m "Allow deployments to choose their forge credentials"
```

### Task 2: Forge-Symmetric Existing CLI and Webhook Startup

**Files:**
- Modify: `src/hone/config.py:20-103`, `src/hone/cli.py:98-151`, `src/hone/cli.py:171-201`, `src/hone/server.py:135-196`, `src/hone/server.py:278-314`
- Test: `tests/test_config.py`, `tests/test_cli.py`, `tests/test_server.py`

**Interfaces:**
- Consumes: optional groups and GitLab settings from Task 1.
- Produces: `Settings.bitbucket_webhook_secret`, `validate_serve_webhooks(settings) -> list[str]`, `create_app(enqueue, *, bitbucket_secret=None, bitbucket_workspace=None, github_secret=None, github_owner=None, gitlab_signing_token=None, gitlab_namespace=None)`, and `/webhook/bitbucket`. GitLab enters the shared secret gate here; its client/route wiring follows in Tasks 5 and 6.

- [ ] **Step 1: Write failing Bitbucket migration and single-GitHub tests**

Add or update tests so the final external names, not interim names, drive the implementation:

```python
def test_bitbucket_webhook_secret_uses_forge_name(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    settings = load_settings({**FULL_ENV,
                              "BITBUCKET_WEBHOOK_SECRET": "bb-secret"})
    assert settings.bitbucket_webhook_secret == "bb-secret"


def test_review_bitbucket_url_requires_bitbucket_group(
        tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(
        "hone.cli.load_settings",
        lambda: _settings(
            tmp_path, bitbucket_email=None, bitbucket_username=None,
            bitbucket_api_key=None, bitbucket_workspace=None,
            github_token="gh", github_owner="octo-org"))
    monkeypatch.setattr("hone.cli.load_dotenv", lambda: None)
    rc = main([
        "review", "https://bitbucket.org/ws/repo/pull-requests/7"])
    assert rc == 2
    assert "BITBUCKET_EMAIL" in capsys.readouterr().err
```

Change `_settings` and direct fixtures to use `bitbucket_webhook_secret=None`. Change the Bitbucket-only startup test to expect `BITBUCKET_WEBHOOK_SECRET is required for serve`. Add a GitHub-only-without-secret variant using `SimpleNamespace` or `_settings` with every Bitbucket field `None`.

- [ ] **Step 2: Convert Bitbucket server fixtures to the new route/signature**

Replace every `create_app(secret=SECRET, allowed_workspace="hmdatasolutions", enqueue=queued.append)` with:

```python
create_app(
    bitbucket_secret=SECRET,
    bitbucket_workspace="hmdatasolutions",
    enqueue=queued.append,
)
```

For the non-ASCII signature and enqueue-failure tests, preserve their local `client`/`full_queue` expressions but use the same Bitbucket keyword names. Change the Bitbucket post helper's final call to `client.post("/webhook/bitbucket", content=body, headers=headers)`. Add:

```python
def test_bitbucket_route_is_absent_when_not_configured():
    queued = []
    app = create_app(enqueue=queued.append)
    client = TestClient(app)
    assert client.get("/health").status_code == 200
    assert client.post("/webhook/bitbucket", content=b"{}").status_code == 404
```

- [ ] **Step 3: Run the targeted tests and confirm migration failures**

Run: `uv run pytest tests/test_config.py tests/test_cli.py tests/test_server.py -q`

Expected: failures on the renamed field/route, missing Bitbucket review gate, and optional startup behavior.

- [ ] **Step 4: Complete the secret rename in Settings and loading**

Replace `Settings.webhook_secret` with `bitbucket_webhook_secret` and load only the new variable:

```python
        bitbucket_webhook_secret=(
            source.get("BITBUCKET_WEBHOOK_SECRET") or None),
```

Update every product and test reference from `webhook_secret` to `bitbucket_webhook_secret`; do not retain a compatibility property.

- [ ] **Step 5: Add one shared serve-secret validator**

In `server.py`, import `ConfigError` and define:

```python
def validate_serve_webhooks(settings: Settings) -> list[str]:
    """Return missing secrets when at least one forge can still mount."""
    configured = [
        (bool(settings.bitbucket_api_key),
         bool(settings.bitbucket_webhook_secret),
         "BITBUCKET_WEBHOOK_SECRET"),
        (bool(settings.github_token),
         bool(settings.github_webhook_secret),
         "GITHUB_WEBHOOK_SECRET"),
        (bool(settings.gitlab_token),
         bool(settings.gitlab_webhook_signing_token),
         "GITLAB_WEBHOOK_SIGNING_TOKEN"),
    ]
    enabled = [entry for entry in configured if entry[0]]
    missing = [env for _, has_secret, env in enabled if not has_secret]
    if not enabled or len(missing) == len(enabled):
        if len(enabled) == 1:
            message = f"{missing[0]} is required for serve"
        else:
            message = "no forge has a webhook secret configured for serve"
        raise ConfigError(message)
    return missing
```

In `cli._serve`, call `validate_serve_webhooks(settings)` inside the existing `try/except ConfigError` before logging or constructing clients. In `server.serve`, call the same function, convert its `ConfigError` to `SystemExit(str(error))`, and log one warning for each returned variable naming its unmounted route. This removes the old unconditional Bitbucket refusal and GitHub-specific secret block.

- [ ] **Step 6: Mount each configured route through optional arguments**

Set the application signature to:

```python
def create_app(
    enqueue,
    *,
    bitbucket_secret=None,
    bitbucket_workspace=None,
    github_secret=None,
    github_owner=None,
    gitlab_signing_token=None,
    gitlab_namespace=None,
):
```

Put the existing Bitbucket decorator/handler under `if bitbucket_secret and bitbucket_workspace:` at `/webhook/bitbucket`. Keep its payload and trust logic unchanged. Put GitHub under its existing condition. GitLab is mounted in Task 6.

Pass all available settings from `serve` using keyword arguments. `serve` constructs its queue/worker only after the shared validation passes.

- [ ] **Step 7: Construct only enabled CLI clients and gate Bitbucket review**

In `_serve`, initialize empty `forges` and `repo_managers`; add Bitbucket only when `settings.bitbucket_api_key` is set and GitHub only when `settings.github_token` is set. In `main`, add:

```python
    if forge_name == "bitbucket" and not settings.bitbucket_api_key:
        print("error: BITBUCKET_EMAIL, BITBUCKET_API_KEY, and "
              "BITBUCKET_WORKSPACE are required to review a Bitbucket PR",
              file=sys.stderr)
        return 2
```

Retain the GitHub check. Keep construction of a matched enabled forge unchanged.

- [ ] **Step 8: Test all startup combinations without binding a port**

Patch `uvicorn.run` and use `SimpleNamespace` fixtures containing all three groups. Cover:

Use this fixture builder and explicit parametrization in `test_server.py`:

```python
def make_serve_settings(forge, *, with_secret):
    settings = SimpleNamespace(
        bitbucket_api_key=None, bitbucket_webhook_secret=None,
        bitbucket_workspace="ws", github_token=None, github_owner="octo",
        github_webhook_secret=None, gitlab_token=None,
        gitlab_url="https://gitlab.com", gitlab_namespace="engineering",
        gitlab_webhook_signing_token=None, port=8420)
    credential = {
        "bitbucket": "bitbucket_api_key",
        "github": "github_token",
        "gitlab": "gitlab_token",
    }[forge]
    secret = {
        "bitbucket": "bitbucket_webhook_secret",
        "github": "github_webhook_secret",
        "gitlab": "gitlab_webhook_signing_token",
    }[forge]
    setattr(settings, credential, "token")
    if with_secret:
        setattr(settings, secret, "secret")
    return settings


@pytest.mark.parametrize("forge,missing_env", [
    ("bitbucket", "BITBUCKET_WEBHOOK_SECRET"),
    ("github", "GITHUB_WEBHOOK_SECRET"),
    ("gitlab", "GITLAB_WEBHOOK_SIGNING_TOKEN"),
])
def test_single_forge_without_secret_refuses(
        forge, missing_env, monkeypatch):
    def fail_run(*args, **kwargs):
        raise AssertionError("server must not bind")

    monkeypatch.setattr("uvicorn.run", fail_run)
    settings = make_serve_settings(forge, with_secret=False)
    with pytest.raises(SystemExit, match=missing_env):
        serve(settings, process_factory=lambda: lambda req: None)


def test_healthy_forge_warns_and_serves_when_other_secrets_are_missing(
        monkeypatch, caplog):
    settings = make_serve_settings("bitbucket", with_secret=True)
    settings.github_token = "gh-token"
    settings.gitlab_token = "gl-token"
    caplog.set_level("WARNING", logger="hone")
    monkeypatch.setattr("uvicorn.run", lambda *args, **kwargs: None)
    serve(settings, process_factory=lambda: lambda req: None)
    assert "GITHUB_WEBHOOK_SECRET" in caplog.text
    assert "GITLAB_WEBHOOK_SIGNING_TOKEN" in caplog.text
```

- [ ] **Step 9: Run the complete suite**

Run: `uv run pytest -q`

Expected: all tests pass; no test uses `/webhook` or `HONE_WEBHOOK_SECRET`.

- [ ] **Step 10: Commit after explicit confirmation**

```bash
git add src/hone/config.py src/hone/cli.py src/hone/server.py tests/test_config.py tests/test_cli.py tests/test_server.py
git commit -m "Make existing forge startup symmetric"
```

### Task 3: GitLab Forge Client

**Files:**
- Modify: `src/hone/forge.py:11-32`
- Create: `src/hone/gitlab.py`
- Test: `tests/test_gitlab.py`

**Interfaces:**
- Consumes: GitLab REST v4 and `PullRequest`.
- Produces: `GitLabClient(token, base_url, namespace, http=None)`, implementing `get_pull_request`, `get_diffstat`, `get_comments`, and `post_comment`; `PullRequest.source_ref: str | None = None`.

- [ ] **Step 1: Write failing client fixtures for MR mapping and URL encoding**

Create `tests/test_gitlab.py` with:

```python
import json

import httpx
import pytest

from hone.gitlab import GitLabClient

BASE_URL = "https://git.example.com/gitlab/"
MR = {
    "iid": 7,
    "title": "Add thing",
    "description": "does a thing",
    "author": {"username": "octo"},
    "source_branch": "feature",
    "sha": "a" * 40,
    "target_branch": "main",
    "diff_refs": {"start_sha": "b" * 40},
}


def make_client(handler):
    return GitLabClient(
        token="gl-token", base_url=BASE_URL,
        namespace="engineering/platform",
        http=httpx.Client(transport=httpx.MockTransport(handler)))


def test_get_pull_request_maps_iid_and_encoded_project_path():
    def handler(request):
        assert request.headers["private-token"] == "gl-token"
        assert b"/gitlab/api/v4/projects/engineering%2Fplatform%2Fhone/" in request.url.raw_path
        assert request.url.path.endswith("/merge_requests/7")
        return httpx.Response(200, json=MR)

    pr = make_client(handler).get_pull_request("hone", 7)
    assert pr.id == 7
    assert pr.author == "octo"
    assert pr.source_branch == "feature"
    assert pr.source_commit == "a" * 40
    assert pr.dest_branch == "main"
    assert pr.dest_commit == "b" * 40
    assert pr.source_ref == "refs/merge-requests/7/head"
```

Add companion cases with `description=None`, `author=None`, and `diff_refs=None`, asserting `description == ""`, `author == "unknown"`, and `dest_commit == ""`.

- [ ] **Step 2: Write failing diffstat and pagination tests**

Use a first page with `X-Next-Page: 2` and a second page without the header:

```python
def test_get_diffstat_maps_patch_counts_statuses_and_pages():
    def handler(request):
        page = request.url.params["page"]
        if page == "1":
            return httpx.Response(200, headers={"X-Next-Page": "2"}, json=[{
                "new_path": "new.py", "old_path": "old.py",
                "new_file": False, "deleted_file": False,
                "renamed_file": True,
                "diff": "@@ -1 +1 @@\n-old\n+new\n+++literal\n---literal\n",
            }])
        assert page == "2"
        return httpx.Response(200, json=[{
            "new_path": "gone.py", "old_path": "gone.py",
            "new_file": False, "deleted_file": True,
            "renamed_file": False, "diff": "",
        }])

    assert make_client(handler).get_diffstat("hone", 7) == [
        ("new.py", "renamed", 2, 2),
        ("gone.py", "removed", 0, 0),
    ]
```

Add added/modified entries and an entry with `collapsed=True`, `too_large=True`, and `diff=""`, asserting zero line totals. Add a handler returning `500` for any method and assert `httpx.HTTPStatusError`. Add a malformed second-page header case (`X-Next-Page: "invalid"`) and assert `ValueError`, ensuring the client neither loops nor silently drops remaining pages.

- [ ] **Step 3: Write failing Note API tests**

```python
def test_comments_are_ascending_and_exclude_non_flat_notes():
    def handler(request):
        assert request.url.params["sort"] == "asc"
        assert request.url.params["order_by"] == "created_at"
        assert request.url.params["per_page"] == "100"
        return httpx.Response(200, json=[
            {"body": "review", "system": False, "internal": False},
            {"body": "system", "system": True},
            {"body": "internal", "internal": True},
            {"body": "diff", "position": {"new_line": 4}},
        ])

    assert make_client(handler).get_comments("hone", 7) == ["review"]


def test_comments_follow_next_page_without_reordering():
    def handler(request):
        if request.url.params["page"] == "1":
            return httpx.Response(
                200, headers={"X-Next-Page": "2"},
                json=[{"body": "oldest"}])
        return httpx.Response(200, json=[{"body": "newest"}])

    assert make_client(handler).get_comments("hone", 7) == [
        "oldest", "newest"]


def test_post_comment_sends_body():
    seen = {}
    def handler(request):
        seen["body"] = request.read()
        assert request.method == "POST"
        return httpx.Response(201, json={"id": 1})

    make_client(handler).post_comment("hone", 7, "hello **world**")
    assert json.loads(seen["body"]) == {"body": "hello **world**"}
```

- [ ] **Step 4: Run the client tests and confirm import/behavior failures**

Run: `uv run pytest tests/test_gitlab.py -q`

Expected: collection fails initially because `hone.gitlab` does not exist; after the module skeleton exists, behavioral tests drive each method.

- [ ] **Step 5: Add the source-ref contract and implement the thin client**

First append this field to `PullRequest`; existing constructors keep working because it has a default:

```python
    source_ref: str | None = None
```

Then create `gitlab.py` with this structure:

```python
from __future__ import annotations

from urllib.parse import quote

import httpx

from .forge import PullRequest

PER_PAGE = 100


class GitLabClient:
    def __init__(self, token, base_url, namespace, http=None):
        self.namespace = namespace
        self._headers = {"PRIVATE-TOKEN": token}
        self._api_url = base_url.rstrip("/") + "/api/v4"
        self._http = http or httpx.Client(timeout=30, follow_redirects=True)

    def _project_url(self, repo):
        project = quote(f"{self.namespace}/{repo}", safe="")
        return f"{self._api_url}/projects/{project}"

    def _paginate(self, url, *, params=None):
        items = []
        page = 1
        while True:
            response = self._http.get(
                url, headers=self._headers,
                params={**(params or {}), "per_page": PER_PAGE, "page": page})
            response.raise_for_status()
            items.extend(response.json())
            next_page = response.headers.get("x-next-page")
            if not next_page:
                return items
            page = int(next_page)

    @staticmethod
    def _line_counts(diff):
        added = removed = 0
        for line in (diff or "").splitlines():
            # GitLab's per-file diff normally starts at @@. Exclude actual
            # file headers but retain content such as '+++literal'.
            if line.startswith(("+++ ", "--- ")):
                continue
            added += line.startswith("+")
            removed += line.startswith("-")
        return added, removed
```

Implement the four protocol methods using these exact mappings:

```python
    def get_pull_request(self, repo, pr_id):
        response = self._http.get(
            f"{self._project_url(repo)}/merge_requests/{pr_id}",
            headers=self._headers)
        response.raise_for_status()
        data = response.json()
        return PullRequest(
            id=pr_id,
            title=data["title"],
            description=data.get("description") or "",
            author=(data.get("author") or {}).get("username", "unknown"),
            source_branch=data["source_branch"],
            source_commit=data["sha"],
            dest_branch=data["target_branch"],
            dest_commit=(data.get("diff_refs") or {}).get("start_sha") or "",
            source_ref=f"refs/merge-requests/{pr_id}/head",
        )
```

For `get_diffstat`, status priority is `new_file`, `deleted_file`, `renamed_file`, then `modified`; path is `new_path or old_path`; use `_line_counts`. For comments, paginate with `{"sort": "asc", "order_by": "created_at"}` and return only notes where `system` and `internal` are false and `position` is absent. Post `{"body": markdown}` to `/notes` and raise for HTTP failures.

- [ ] **Step 6: Run client and complete suites**

Run: `uv run pytest tests/test_gitlab.py -q && uv run pytest -q`

Expected: all tests pass, including pagination termination and content lines beginning `+++`/`---`.

- [ ] **Step 7: Commit after explicit confirmation**

```bash
git add src/hone/forge.py src/hone/gitlab.py tests/test_gitlab.py
git commit -m "Read GitLab merge requests through the forge boundary"
```

### Task 4: Nested Mirrors and Merge-Request Source Refs

**Files:**
- Modify: `src/hone/repo.py:46-133`, `src/hone/review.py:45-70`
- Test: `tests/test_repo.py`, `tests/test_review.py`

**Interfaces:**
- Consumes: `PullRequest.source_ref` from Task 3.
- Produces: `RepoManager.ensure_mirror(workspace, repo, source_refs=())`, recursive nested mirror sweeping, and traversal-safe mirror paths. `run_review` passes `(pr.source_ref,)` when set and `()` otherwise.

- [ ] **Step 1: Write a failing source-ref-only worktree test**

Add to the repository tests:

```python
MR_REF = "refs/merge-requests/7/head"


def test_extra_ref_makes_unbranched_commit_available(manager, fixture_repo):
    fixture_repo["git"]("update-ref", MR_REF, fixture_repo["head_sha"])
    fixture_repo["git"]("checkout", "-q", "main")
    fixture_repo["git"]("branch", "-D", "feature")

    mirror = manager.ensure_mirror(
        "engineering/platform", "repo", source_refs=(MR_REF,))
    assert fixture_repo["git"](
        "-C", str(mirror), "rev-parse", MR_REF).strip() == fixture_repo["head_sha"]

    worktree = manager.create_worktree(mirror, fixture_repo["head_sha"])
    assert (worktree.path / "app.py").read_text() == "def run():\n    return 'new'\n"


def test_extra_ref_is_refreshed_on_existing_mirror(manager, fixture_repo):
    mirror = manager.ensure_mirror("ws", "repo")
    fixture_repo["git"]("update-ref", MR_REF, fixture_repo["head_sha"])
    manager.ensure_mirror("ws", "repo", source_refs=(MR_REF,))
    assert fixture_repo["git"](
        "-C", str(mirror), "rev-parse", MR_REF).strip() == fixture_repo["head_sha"]
```

- [ ] **Step 2: Write failing nested sweep and path-containment tests**

```python
def test_sweep_discovers_nested_namespace_mirrors(manager, fixture_repo):
    mirror = manager.ensure_mirror("engineering/platform", "repo")
    worktree = manager.create_worktree(mirror, fixture_repo["head_sha"])
    assert manager.sweep_stale_worktrees() == 1
    assert not worktree.path.exists()


@pytest.mark.parametrize("workspace,repo", [
    ("../outside", "repo"),
    ("/absolute/outside", "repo"),
    ("ws", "../../outside"),
])
def test_mirror_paths_cannot_escape_data_dir(manager, workspace, repo):
    with pytest.raises(GitError, match="escapes"):
        manager.ensure_mirror(workspace, repo)
```

- [ ] **Step 3: Write a failing run_review source-ref propagation test**

Use the actual fixture repository and import `replace` from `dataclasses`. Add these tests after `_runnable_responses` is defined:

```python
def capture_ensure_refs(monkeypatch, manager):
    seen = []
    real_ensure = manager.ensure_mirror

    def ensure_spy(workspace, repo, source_refs=()):
        seen.append(tuple(source_refs))
        return real_ensure(workspace, repo, source_refs=source_refs)

    monkeypatch.setattr(manager, "ensure_mirror", ensure_spy)
    return seen


def test_review_passes_source_ref_to_mirror(
        tmp_path, fixture_repo, monkeypatch):
    from hone.repo import RepoManager

    fixture_repo["git"]("update-ref", MR_REF, fixture_repo["head_sha"])
    manager = RepoManager(
        data_dir=tmp_path / "data", username="e", api_key="k",
        remote_url_for=lambda ws, repo: fixture_repo["url"])
    seen_refs = capture_ensure_refs(monkeypatch, manager)
    forge = FakeBitbucket(fixture_repo)
    forge._pr = replace(forge._pr, source_ref=MR_REF)
    monkeypatch.setattr(
        "hone.review.make_client",
        lambda api_key, base_url=None: FakeClientWrapper(
            _runnable_responses()))

    result = run_review(
        ReviewJob(workspace="ws", repo="repo", pr_id=7, dry_run=True),
        forge=forge, repos=manager, api_key="fake")

    assert result.posted is True
    assert seen_refs == [(MR_REF,)]


def test_review_without_source_ref_passes_no_extra_refs(
        tmp_path, fixture_repo, monkeypatch):
    from hone.repo import RepoManager

    manager = RepoManager(
        data_dir=tmp_path / "data", username="e", api_key="k",
        remote_url_for=lambda ws, repo: fixture_repo["url"])
    seen_refs = capture_ensure_refs(monkeypatch, manager)
    monkeypatch.setattr(
        "hone.review.make_client",
        lambda api_key, base_url=None: FakeClientWrapper(
            _runnable_responses()))

    result = run_review(
        ReviewJob(workspace="ws", repo="repo", pr_id=7, dry_run=True),
        forge=FakeBitbucket(fixture_repo), repos=manager, api_key="fake")

    assert result.posted is True
    assert seen_refs == [()]
```

- [ ] **Step 4: Run the new tests and confirm failures**

Run: `uv run pytest tests/test_repo.py tests/test_review.py -q`

Expected: `ensure_mirror` rejects the new keyword, nested worktrees are not swept, traversal paths are accepted, and the review spy sees no refs.

- [ ] **Step 5: Implement safe mirror paths and extra fetches**

Import `Sequence` from `collections.abc`. Change the method and path setup:

```python
    def ensure_mirror(
        self, workspace: str, repo: str,
        source_refs: Sequence[str] = (),
    ) -> Path:
        mirrors_root = self.data_dir / "mirrors"
        mirror = mirrors_root / workspace / f"{repo}.git"
        if not mirror.resolve().is_relative_to(mirrors_root.resolve()):
            raise GitError("mirror path escapes the configured data directory")
```

Perform the containment check before `mirror.exists()`, directory creation, clone, or fetch. After ordinary clone/config/fetch, add:

```python
        for ref in source_refs:
            run_git(["fetch", "origin", f"+{ref}:{ref}"], cwd=mirror,
                    extra_header=self._auth_header)
```

Return `mirror` afterward. Existing calls without refs retain their old behavior. Change mirror discovery to `for mirror in mirrors.rglob("*.git"):` while retaining the surrounding safeguards.

- [ ] **Step 6: Pass the PR source ref through review orchestration**

In `run_review`:

```python
    source_refs = (pr.source_ref,) if pr.source_ref else ()
    mirror = repos.ensure_mirror(
        job.workspace, job.repo, source_refs=source_refs)
```

Make no other change to mute/dedup order, agent invocation, posting, or cleanup.

- [ ] **Step 7: Run repository/review tests and the full suite**

Run: `uv run pytest tests/test_repo.py tests/test_review.py -q && uv run pytest -q`

Expected: all tests pass, including new/existing mirror ref fetches and no-op behavior for absent source refs.

- [ ] **Step 8: Commit after explicit confirmation**

```bash
git add src/hone/repo.py src/hone/review.py tests/test_repo.py tests/test_review.py
git commit -m "Fetch source commits safely from GitLab merge-request refs"
```

### Task 5: GitLab CLI Review and Client Wiring

**Files:**
- Modify: `src/hone/cli.py:29-61`, `src/hone/cli.py:98-151`, `src/hone/cli.py:154-218`
- Test: `tests/test_cli.py`

**Interfaces:**
- Consumes: Task 1 settings, Task 3 client, Task 4 repo behavior, Task 2 optional dispatch.
- Produces: `parse_pr_url(url, gitlab_url=None)` and `_gitlab_repos(settings, data_dir)`. `hone review` accepts `<GITLAB_URL>/<namespace>/<project>/-/merge_requests/<iid>`.

- [ ] **Step 1: Write failing URL parser tests**

```python
@pytest.mark.parametrize("url,namespace,repo", [
    ("https://gitlab.com/group/project/-/merge_requests/9", "group", "project"),
    ("https://git.example.com/gitlab/group/sub/project/-/merge_requests/9",
     "group/sub", "project"),
])
def test_parse_valid_gitlab_url(url, namespace, repo):
    base = "https://gitlab.com" if "gitlab.com" in url else "https://git.example.com/gitlab"
    assert parse_pr_url(url, gitlab_url=base) == (
        "gitlab", namespace, repo, 9)


@pytest.mark.parametrize("url", [
    "https://evil.example/group/project/-/merge_requests/9",
    "https://git.example.com/gitlab-evil/group/project/-/merge_requests/9",
    "https://gitlab.com/group/../project/-/merge_requests/9",
    "https://gitlab.com/group/project/-/merge_requests/9/diffs",
])
def test_parse_rejects_wrong_or_traversal_gitlab_urls(url):
    base = "https://gitlab.com" if "gitlab.com" in url else "https://git.example.com/gitlab"
    with pytest.raises(ValueError):
        parse_pr_url(url, gitlab_url=base)
```

Ensure the first test calls URLs with `strip()` behavior too, and existing Bitbucket/GitHub tests remain unchanged without the optional argument.

- [ ] **Step 2: Write failing mirror isolation and GitLab-only review tests**

Import `_gitlab_repos`. Add:

```python
def test_gitlab_repos_use_their_own_data_dir_subtree(tmp_path):
    settings = _settings(
        tmp_path, gitlab_token="gl", gitlab_url="https://gitlab.com",
        gitlab_namespace="engineering")
    assert _gitlab_repos(settings, tmp_path).data_dir == tmp_path / "gitlab"
```

Add a full GitLab-only `main(["review", url, "--dry-run"])` test: all Bitbucket fields are `None`; GitLab credentials are present; `GitLabClient`, `_gitlab_repos`, `configure_logging`, and `run_review` are monkeypatched. The fake manager has `sweep_stale_worktrees() -> 0`; the fake review returns `SimpleNamespace(skipped=False, final_text="review", posted=True)` and captures kwargs. Assert rc 0, namespace `"group/sub"`, repo `"project"`, IID 9, no Bitbucket client construction, and one dry-run job.

Add the inverse error case with GitHub-only settings and a configured-GitLab URL passed to `parse_pr_url` in isolation; for `main`, a missing configured base cannot recognize an arbitrary self-managed host, so the unconfigured error test must use GitLab.com with settings from a monkeypatched `load_settings` that includes `gitlab_url` but has `gitlab_token=None` only if manually constructing settings. Prefer direct client-construction tests and the explicit `gitlab_token` gate test through a settings fixture with `gitlab_url="https://gitlab.com"`.

- [ ] **Step 3: Run parser/CLI tests and confirm failures**

Run: `uv run pytest tests/test_cli.py -q`

Expected: parse signature rejects `gitlab_url`, GitLab helper/client do not exist, and GitLab-only review is unsupported.

- [ ] **Step 4: Add GitLab parsing and mirror construction**

Import `GitLabClient`. Add:

```python
def _gitlab_repos(settings: Settings, data_dir) -> RepoManager:
    return RepoManager(
        data_dir=data_dir / "gitlab", username="oauth2",
        api_key=settings.gitlab_token,
        remote_url_for=lambda namespace, repo: (
            f"{settings.gitlab_url}/{namespace}/{repo}.git"))
```

Extend `parse_pr_url`:

```python
def parse_pr_url(url: str, gitlab_url: str | None = None):
    url = url.strip()
    match = _BITBUCKET_PR_URL.fullmatch(url)
    if match:
        return ("bitbucket", match.group(1), match.group(2),
                int(match.group(3)))
    match = _GITHUB_PR_URL.fullmatch(url)
    if match:
        return ("github", match.group(1), match.group(2),
                int(match.group(3)))
    if gitlab_url:
        pattern = (
            re.escape(gitlab_url.rstrip("/"))
            + r"/(.+)/([^/]+)/-/merge_requests/(\d+)")
        match = re.fullmatch(pattern, url)
        if match:
            namespace = match.group(1)
            segments = namespace.split("/")
            if all(segment not in {"", ".", ".."} for segment in segments):
                return "gitlab", namespace, match.group(2), int(match.group(3))
    raise ValueError(f"not a supported Bitbucket, GitHub, or GitLab URL: {url}")
```

The dynamic exact full match prevents lookalike base paths and extra MR suffixes. The existing other-forge matches run first.

- [ ] **Step 5: Load settings before dispatch and wire GitLab construction**

Swap the settings-loading and URL-parsing blocks in `main`, then call `parse_pr_url(args.url, gitlab_url=settings.gitlab_url)`. Add the config gate:

```python
    if forge_name == "gitlab" and not settings.gitlab_token:
        print("error: GITLAB_TOKEN, GITLAB_URL, and GITLAB_NAMESPACE are "
              "required to review a GitLab merge request", file=sys.stderr)
        return 2
```

Add an `elif forge_name == "gitlab"` construction branch using the parsed namespace and `_gitlab_repos`. Retain Bitbucket as the final branch only after its Task 2 gate.

In `_serve`, add GitLab's configured client using the configured namespace and its isolated mirror manager. `build_process` already keys by `req.forge`; extend `test_build_process_dispatches_on_req_forge` with a third object pair and a `forge="gitlab"` request, asserting exact object identity.

- [ ] **Step 6: Run CLI and full suites**

Run: `uv run pytest tests/test_cli.py -q && uv run pytest -q`

Expected: all tests pass for configured GitLab CLI review, existing forges, construction isolation, and wrong base/path rejection.

- [ ] **Step 7: Commit after explicit confirmation**

```bash
git add src/hone/cli.py tests/test_cli.py
git commit -m "Dispatch merge-request reviews to the configured GitLab instance"
```

### Task 6: GitLab Signed Webhooks and Comment Commands

**Files:**
- Modify: `src/hone/server.py:1-45`, `src/hone/server.py:71-138`, `src/hone/server.py:196-255`, `src/hone/server.py:278-314`
- Test: `tests/test_server.py`

**Interfaces:**
- Consumes: `GITLAB_WEBHOOK_SIGNING_TOKEN`, GitLab settings, shared `_route_command`, and Task 2 `create_app` arguments.
- Produces: `_valid_gitlab(secret: str, body: bytes, message_id: str | None, timestamp: str | None, signatures: str | None) -> bool`, `_gitlab_command_from_comment(payload: dict, *, workspace: str, repo: str, pr_id: int)`, and `/webhook/gitlab`; existing forge routes and queue semantics remain unchanged.

- [ ] **Step 1: Build signed GitLab fixtures and failing happy-path tests**

Add test imports/constants/helpers:

```python
import base64

GITLAB_KEY = b"a test signing key with adequate entropy"
GITLAB_SECRET = "whsec_" + base64.b64encode(GITLAB_KEY).decode()
GITLAB_NAMESPACE = "engineering"
GITLAB_NOW = 1_800_000_000


def sign_gitlab(body: bytes, *, timestamp=str(GITLAB_NOW), message_id="msg-1"):
    signed = f"{message_id}.{timestamp}.".encode() + body
    digest = hmac.new(GITLAB_KEY, signed, hashlib.sha256).digest()
    return "v1," + base64.b64encode(digest).decode()


@pytest.fixture
def gitlab_receiver(monkeypatch):
    monkeypatch.setattr("hone.server.time.time", lambda: GITLAB_NOW)
    queued = []
    app = create_app(
        enqueue=queued.append,
        gitlab_signing_token=GITLAB_SECRET,
        gitlab_namespace=GITLAB_NAMESPACE)
    return TestClient(app), queued


def gitlab_mr_payload(action="open"):
    return {
        "project": {"path_with_namespace": "engineering/platform/hone"},
        "object_attributes": {"action": action, "iid": 9},
    }


def post_gitlab(client, body, *, event="Merge Request Hook",
                signature=None, timestamp=str(GITLAB_NOW), message_id="msg-1"):
    headers = {
        "X-Gitlab-Event": event,
        "webhook-id": message_id,
        "webhook-timestamp": timestamp,
    }
    if signature is not None:
        headers["webhook-signature"] = signature
    return client.post("/webhook/gitlab", content=body, headers=headers)


@pytest.mark.parametrize("action", ["open", "reopen", "update"])
def test_gitlab_review_actions_enqueue(gitlab_receiver, action):
    client, queued = gitlab_receiver
    body = json.dumps(gitlab_mr_payload(action)).encode()
    response = post_gitlab(client, body, signature=sign_gitlab(body))
    assert response.status_code == 200
    assert queued == [ReviewRequest(
        workspace="engineering/platform", repo="hone", pr_id=9,
        forge="gitlab")]
```

Add ignored tests for `close`, `merge`, `approved`, and an unknown event, and a 404 test against an app with no GitLab arguments.

- [ ] **Step 2: Write failing signature, freshness, and malformed-input tests**

Cover each through HTTP, with `raise_server_exceptions=False` for malformed cases:

```python
@pytest.mark.parametrize("timestamp", [
    "", "not-a-number", str(GITLAB_NOW - 301), str(GITLAB_NOW + 301),
])
def test_gitlab_bad_or_stale_timestamp_is_forbidden(gitlab_receiver, timestamp):
    client, queued = gitlab_receiver
    body = json.dumps(gitlab_mr_payload()).encode()
    response = post_gitlab(
        client, body, timestamp=timestamp,
        signature=sign_gitlab(body, timestamp=timestamp))
    assert response.status_code == 403
    assert queued == []


def test_gitlab_accepts_one_of_multiple_signatures(gitlab_receiver):
    client, queued = gitlab_receiver
    body = json.dumps(gitlab_mr_payload()).encode()
    response = post_gitlab(
        client, body,
        signature=f"v2,ignored v1,not-the-signature {sign_gitlab(body)}")
    assert response.status_code == 200
    assert len(queued) == 1
```

Also cover missing IDs/signatures, wrong signatures, a tampered raw body, `v2`-only signatures, and unsigned legacy `X-Gitlab-Token` input. Build apps with signing tokens `not-whsec`, `whsec_!!!`, and `whsec_`; each must return 403 rather than raising. Send a Latin-1 non-ASCII signature header as raw bytes and assert 403.

- [ ] **Step 3: Write failing namespace and malformed payload tests**

- `engineering-other/hone` and `someone/hone`: ignored 200, no enqueue.
- `engineering/platform/hone`: accepted.
- `engineering` with no slash, an empty project, or missing `path_with_namespace`: ignored 200, no exception.
- A valid request whose injected `enqueue` raises `ValueError`: response 500 and the error is not swallowed as malformed JSON.

- [ ] **Step 4: Write failing Note Hook command tests**

Create this payload factory and poster:

```python
def gitlab_note_payload(
        text="@hone mute", *, action="create", actor=1001, author=1001,
        noteable_type="MergeRequest", system=False, internal=False,
        note_type=None, position=None):
    attributes = {
        "action": action, "note": text, "noteable_type": noteable_type,
        "author_id": actor, "system": system, "internal": internal,
    }
    if note_type is not None:
        attributes["type"] = note_type
    if position is not None:
        attributes["position"] = position
    return {
        "project": {"path_with_namespace": "engineering/platform/hone"},
        "object_attributes": attributes,
        "merge_request": {"iid": 9, "author_id": author},
    }


def post_gitlab_note(client, payload):
    body = json.dumps(payload).encode()
    return post_gitlab(
        client, body, event="Note Hook", signature=sign_gitlab(body))
```

Cover:

- mute/unmute and forced review enqueue with `forge="gitlab"`;
- case/whitespace normalization and prose rejection;
- actor mismatch and missing actor/author IDs;
- hone marker sentinel suppression;
- `action="update"`, issue notes, system/internal notes, `note_type="DiffNote"`, and a non-null position are all ignored;
- ordinary comments trigger nothing.

- [ ] **Step 5: Run the new server tests and confirm failures**

Run: `uv run pytest tests/test_server.py -q`

Expected: GitLab route 404s and no authentication/event implementation; existing tests must otherwise remain green.

- [ ] **Step 6: Implement Standard Webhooks verification**

Add `base64`, `binascii`, and `time` imports. Implement a total-function validator that returns `False` for every malformed input:

```python
def _valid_gitlab(
        secret: str, body: bytes, message_id: str | None,
        timestamp: str | None, signatures: str | None) -> bool:
    try:
        if not message_id or not timestamp or not signatures:
            return False
        if not secret.startswith("whsec_"):
            return False
        timestamp_number = int(timestamp)
        if abs(time.time() - timestamp_number) > 300:
            return False
        key = base64.b64decode(secret[6:], validate=True)
        if not key:
            return False
        prefix = f"{message_id}.{timestamp}.".encode("ascii")
    except (ValueError, UnicodeError, binascii.Error):
        return False

    digest = hmac.new(key, prefix + body, hashlib.sha256).digest()
    expected = base64.b64encode(digest).encode()
    for candidate in signatures.split():
        version, separator, encoded = candidate.partition(",")
        if separator and version == "v1" and hmac.compare_digest(
                expected, encoded.encode()):
            return True
    return False
```

No other header is an authentication substitute. Read the body before JSON parsing and return 403 on any validation failure.

- [ ] **Step 7: Add GitLab event extraction and routing**

Mount only when both `gitlab_signing_token` and `gitlab_namespace` are present. Keep `enqueue` outside shape-error guards.

```python
    if gitlab_signing_token and gitlab_namespace:
        @app.post("/webhook/gitlab")
        async def webhook_gitlab(request: Request) -> PlainTextResponse:
            body = await request.body()
            if not _valid_gitlab(
                    gitlab_signing_token, body,
                    request.headers.get("webhook-id"),
                    request.headers.get("webhook-timestamp"),
                    request.headers.get("webhook-signature")):
                return PlainTextResponse("forbidden", status_code=403)
```

Read `X-Gitlab-Event`, ignore unknown events with 200, then parse JSON and extract:

```python
            full_path = payload["project"]["path_with_namespace"]
            namespace, separator, slug = full_path.rpartition("/")
            if not separator or not namespace or not slug:
                raise ValueError("invalid GitLab project path")
```

Fail soft for `KeyError`, `TypeError`, `ValueError`, `AttributeError`, and JSON parsing errors. After the shape guard:

```python
            if not (namespace == gitlab_namespace
                    or namespace.startswith(gitlab_namespace + "/")):
                return PlainTextResponse("ignored", status_code=200)
```

For MR hooks, require `object_attributes.action` in `{"open", "reopen", "update"}` and integer IID. Enqueue `ReviewRequest(workspace=namespace, repo=slug, pr_id=iid, forge="gitlab")`.

Add this helper beside the other forge comment extractors:

```python
def _gitlab_command_from_comment(
        payload: dict, *, workspace: str, repo: str, pr_id: int):
    attributes = payload.get("object_attributes") or {}
    merge_request = payload.get("merge_request") or {}
    return _route_command(
        attributes.get("note") or "", attributes.get("author_id"),
        merge_request.get("author_id"), forge="gitlab",
        workspace=workspace, repo=repo, pr_id=pr_id)
```

For Note Hooks, apply all Step 4 filters and safely extract `iid = payload["merge_request"]["iid"]` inside the shape guard, then call `_gitlab_command_from_comment(payload, workspace=namespace, repo=slug, pr_id=iid)`.

Enqueue only non-`None` commands. Protected malformed extraction remains inside the shape guard; `enqueue` remains outside it.

- [ ] **Step 8: Pass GitLab mount arguments from serve**

Update `serve`'s `create_app` call with:

```python
            gitlab_signing_token=(
                settings.gitlab_webhook_signing_token
                if settings.gitlab_token else None),
            gitlab_namespace=(
                settings.gitlab_namespace if settings.gitlab_token else None),
```

The Task 2 shared gate owns missing-secret warnings and zero-route refusal. No GitLab-specific serve exception is added.

- [ ] **Step 9: Run server and complete suites**

Run: `uv run pytest tests/test_server.py -q && uv run pytest -q`

Expected: all signature/freshness/event/command tests pass; all legacy-token and malformed-auth cases return 403; existing Bitbucket/GitHub behavior remains green.

- [ ] **Step 10: Commit after explicit confirmation**

```bash
git add src/hone/server.py tests/test_server.py
git commit -m "Authenticate GitLab reviews at the webhook boundary"
```

### Task 7: Documentation, Migration Notes, and Final Verification

**Files:**
- Modify: `.env.example`, `README.md`, `pyproject.toml:4`, `AGENTS.md`

**Interfaces:**
- Consumes: the complete behavior from Tasks 1-6.
- Produces: operator instructions and normative project notes matching the implementation, with no remaining claim that Bitbucket is mandatory or GitLab/Gitea is the next forge.

- [ ] **Step 1: Replace the environment example with three independent groups**

Use this final `.env.example` content:

```dotenv
LLM_API_KEY=
# Model id expected by the configured Anthropic-compatible endpoint.
LLM_MODEL=
# Unset = Anthropic directly; set for an Anthropic-Messages-API-compatible proxy.
# LLM_BASE_URL=https://api.synthetic.new/anthropic

# Configure at least one complete forge group. Leave other groups unset.
# BITBUCKET_EMAIL=you@example.com
# BITBUCKET_USERNAME=
# BITBUCKET_API_KEY=
# BITBUCKET_WORKSPACE=
# Required to serve Bitbucket webhooks; not required for `hone review`.
# BITBUCKET_WEBHOOK_SECRET=

# GITHUB_TOKEN=
# GITHUB_OWNER=
# Required to serve GitHub webhooks; not required for `hone review`.
# GITHUB_WEBHOOK_SECRET=

# GITLAB_TOKEN=
# Explicit base URL, including any self-managed relative URL path.
# GITLAB_URL=https://gitlab.com
# Full user/group path pinned by the webhook route.
# GITLAB_NAMESPACE=engineering
# GitLab 19.1+ Standard Webhooks signing token (with the whsec_ prefix); review-only does not need it.
# GITLAB_WEBHOOK_SIGNING_TOKEN=

# HONE_DATA_DIR=~/.local/share/hone
# HONE_REPO_CONFIG=repos.toml
# HONE_MAX_TURNS=15
# HONE_PORT=8420
```

- [ ] **Step 2: Rewrite README setup, usage, and webhook instructions**

Document all of the following with concrete examples:

```console
uv run hone review https://bitbucket.org/your-workspace/your-repo/pull-requests/7 --dry-run
uv run hone review https://github.com/your-owner/your-repo/pull/7 --dry-run
uv run hone review https://gitlab.com/your-group/your-project/-/merge_requests/7 --dry-run
uv run hone review https://git.example.com/gitlab/your-group/subgroup/your-project/-/merge_requests/7 --dry-run
```

State explicitly:

- at least one complete forge group is required and `review` uses only the matched forge;
- a GitLab token needs `api` and `read_repository` scopes;
- one GitLab instance and one pinned namespace are supported per deployment, with nested groups;
- `/webhook/bitbucket`, `/webhook/github`, and `/webhook/gitlab` mount only with their forge group and secret;
- serve refuses to start if no route can mount, but warns/skips a secretless forge when another route is healthy;
- Bitbucket uses `X-Hub-Signature`, GitHub uses `X-Hub-Signature-256`, and GitLab requires a GitLab 19.1+ the `whsec_` prefix signing token with fresh Standard Webhooks timestamps (legacy secret tokens are not accepted);
- GitLab subscribes to merge-request events and comment events;
- fork-origin GitLab MRs work through target-project merge-request refs;
- the existing mute/unmute/review commands and delta-review semantics apply to all three forges.

Replace the old tunnel and migration examples with all three route paths. Add a short migration note: rename `HONE_WEBHOOK_SECRET` to `BITBUCKET_WEBHOOK_SECRET` and change `/webhook` to `/webhook/bitbucket`; no aliases exist.

Update README's opening and test/docs sections to name all three forges and link both the original and new design specs.

- [ ] **Step 3: Bring pyproject and AGENTS.md back to current architecture**

Change the package description to:

```toml
description = "Autonomous PR/MR reviewer (Bitbucket, GitHub, GitLab) — an agent-building experiment"
```

In `AGENTS.md`, replace the current GitHub-only optional invariant and bare Bitbucket route assumptions with the implemented three-forge rules. Include these normative points explicitly:

- `src/hone/gitlab.py` is a third structural `Forge`; layout lists GitLab separately from Bitbucket/GitHub.
- Every forge group is optional/all-or-nothing and at least one is required.
- Routes are `/webhook/bitbucket`, `/webhook/github`, and `/webhook/gitlab`; each is HMAC-gated and namespace-pinned. GitLab uses Standard Webhooks `whsec_` key decoding, raw-body HMAC-SHA256, and a five-minute timestamp tolerance; legacy `X-Gitlab-Token` is rejected.
- `serve` refuses only when zero routes can mount and otherwise warns/skips secretless forges.
- Comment commands retain literal matching and stable author-ID equality on all forges; GitLab uses numeric IDs and Note Hooks.
- GitLab notes are requested oldest-first, system/internal/diff notes are excluded, and inline comments remain out of scope.
- GitLab mirrors use `data_dir/gitlab`, nested namespace paths, `oauth2` Basic auth, and target-project `refs/merge-requests/<iid>/head` for forks; mirror containment and extra-ref behavior are part of the trust boundary.
- The Bitbucket environment/route migration has been implemented, so remove the "approved but not implemented" wording and link the new GitLab spec as current design history. Gitea remains unstarted if mentioned.

Preserve the existing eslint accepted-risk paragraph, credential rules, deployment boundaries, and static-check allowlist instructions verbatim.

- [ ] **Step 4: Run final formatting/lint/test verification and inspect the diff**

Run:

```bash
uv run ruff check src tests
uv run pytest
git status --short
sem diff
```

Expected: Ruff reports no errors, every test passes, status shows only intended plan implementation files plus the pre-existing untracked files, and the diff contains no credentials, host-specific deployment data, compatibility aliases, or unrelated rewrites.

- [ ] **Step 5: Commit after explicit confirmation**

```bash
git add .env.example README.md pyproject.toml AGENTS.md
git commit -m "Document independent forge deployment and GitLab setup"
```

Do not add the plan file, unrelated untracked documents, or `.firecrawl/` without separate explicit authorization.
