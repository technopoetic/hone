# Hone Local Docker Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add an isolated Docker runtime for hone servers, one-off reviews, tests, and Ruff in multiple git worktrees.

**Architecture:** One Python/Node image and one Compose service use read-only source with project-scoped volumes for dependencies and review data. Worktree scripts parameterize Compose project names and host-loopback ports without generating files. A new `HONE_HOST` setting retains loopback by default while Docker binds all container interfaces.

**Tech Stack:** Python 3.12, uv 0.12.18, FastAPI/uvicorn, Node.js 22, npm, Docker/Podman, Docker Compose/podman-compose, Bash, pytest.

**Spec:** `docs/prds/2026-12-17-local-docker-design.md`

## Global Constraints

- Production rsync/systemd deployment is unchanged.
- Do not generate per-worktree Compose files or copy secrets into a second env file.
- Use the repository `.env`; never print its contents.
- Use Python 3.12, uv from `ghcr.io/astral-sh/uv:0.12.18`, and Node.js 22 from `node:22-bookworm` (the locked ESLint requires Node.js 22.13+).
- Mount source read-only at `/app`; isolate `/app/.venv`, `/app/node_modules`, and `/data` in named volumes.
- Compose overrides `HONE_DATA_DIR=/data`, `HONE_REPO_CONFIG=/app/repos.toml`, `HONE_HOST=0.0.0.0`, and `HONE_PORT=8420`.
- Publish only as `127.0.0.1:${HONE_LOCAL_PORT:-8420}:8420`; outside Docker, `HONE_HOST` defaults to `127.0.0.1`.
- Use `uv run --frozen`; do not rewrite `uv.lock` or install Python packages with pip.
- Run the container as a non-root user.
- `stop-worktree` and ordinary `down` preserve volumes. Never run `down -v` without an explicit user request.
- One-off reviews run with the webhook service stopped; tests and Ruff may run while it is active.
- Do not delete the user's untracked documentation files or alter running non-hone containers.

## Review Focus

- Occupied host and container ports: allocation must skip both, tested in Task 3.
- Invalid names, missing `.env`, and unavailable Docker: scripts must fail before Compose, tested in Task 3.
- Unhealthy service: startup must not print a success URL, tested in Task 3.
- Registry/proxy failure: real manifest and image-build checks in Task 2 must succeed; host-only tests are not a substitute.
- Mount and lifecycle safety: Tasks 2-4 pin read-only source, loopback-only publication, no scripted `down`, and volume preservation after stopping.

---

### Task 1: Configurable server bind host

**Files:**
- Modify: `src/hone/config.py:39-45,111-115`
- Modify: `src/hone/server.py:584-589`
- Test: `tests/test_config.py`
- Test: `tests/test_server.py:337-343,462-475`

**Interfaces:**
- Consumes: existing `Settings.port`, `load_settings(env)`, and `serve(settings, process_factory=...)`.
- Produces: `Settings.host: str`, loaded from `HONE_HOST` with fallback `127.0.0.1`; uvicorn receives `host=settings.host`.

- [ ] **Step 1: Add failing configuration tests**

Append to `tests/test_config.py`:

```python
def test_host_defaults_to_loopback(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    settings = load_settings(FULL_ENV)
    assert settings.host == "127.0.0.1"


def test_host_from_env(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    settings = load_settings({**FULL_ENV, "HONE_HOST": "0.0.0.0"})
    assert settings.host == "0.0.0.0"
```

- [ ] **Step 2: Verify configuration tests fail**

Run: `uv run pytest tests/test_config.py::test_host_defaults_to_loopback tests/test_config.py::test_host_from_env`

Expected: both fail because `Settings` has no `host` attribute. Docker is not available yet in this task; this host-side command is the pre-Docker baseline and is replaced by Docker execution in Task 4.

- [ ] **Step 3: Add a failing uvicorn host test**

In `make_serve_settings`, add `host="127.0.0.1"` next to `port=8420` so every existing serve fixture models the full settings interface.

Append to `tests/test_server.py`:

```python
def test_serve_uses_configured_host(monkeypatch):
    captured: dict = {}

    def fake_run(app, **kwargs):
        captured.update(kwargs)

    monkeypatch.setattr("uvicorn.run", fake_run)
    settings = make_serve_settings("bitbucket", with_secret=True)
    settings.host = "0.0.0.0"
    serve(settings, process_factory=lambda: lambda req: None)
    assert captured["host"] == "0.0.0.0"
```

Run: `uv run pytest tests/test_server.py::test_serve_uses_configured_host`

Expected: FAIL because uvicorn still receives the hardcoded `127.0.0.1`.

- [ ] **Step 4: Implement the setting and server wiring**

In `Settings`, immediately after `port`:

```python
    host: str = "127.0.0.1"
```

In the `Settings(...)` returned by `load_settings`, immediately after `port`:

```python
        host=source.get("HONE_HOST") or "127.0.0.1",
```

In `server.serve`, retain the security comment but make the Docker exception explicit:

```python
    # Loopback by default: nginx fronts the public edge on the droplet.
    # Docker explicitly sets 0.0.0.0 and publishes only on host loopback.
    # Never expose the raw port on a routable host interface: the handler
    # buffers request.body() before authentication.
    uvicorn.run(app, host=settings.host, port=settings.port,
                log_level="warning")
```

- [ ] **Step 5: Verify the setting and full existing suite**

Run: `uv run pytest tests/test_config.py tests/test_server.py`

Expected: all tests pass, including the pre-existing loopback test.

Run: `uv run pytest`

Expected: all tests pass.

- [ ] **Step 6: Commit the independently testable setting**

```bash
git add src/hone/config.py src/hone/server.py tests/test_config.py tests/test_server.py
git commit -m "Make the server bind host configurable"
```

### Task 2: Docker image, ignore rules, and Compose service

**Files:**
- Create: `.dockerignore`
- Create: `deploy_local/Dockerfile`
- Create: `deploy_local/docker-compose.yml`

**Interfaces:**
- Consumes: `HONE_HOST` from Task 1 and existing `pyproject.toml`, `uv.lock`, `package.json`, and `package-lock.json`.
- Produces: one `hone` Compose service with health at host `127.0.0.1:${HONE_LOCAL_PORT:-8420}/health`, and named volumes `hone_venv`, `hone_node_modules`, and `hone_data` scoped by `COMPOSE_PROJECT_NAME`.

- [ ] **Step 1: Verify the Compose check fails before the files exist**

Run: `docker compose -f deploy_local/docker-compose.yml config --quiet`

Expected: FAIL because the Compose file does not exist.

- [ ] **Step 2: Create `.dockerignore`**

```dockerignore
.git
.worktrees
.venv
node_modules
.env
DEPLOY.local.md
.pytest_cache
**/__pycache__
**/*.pyc
data
logs
*.log
```

This excludes secrets and host dependencies from the build context; the runtime bind mount remains read-only and the dependency volumes remain writable.

- [ ] **Step 3: Create `deploy_local/Dockerfile`**

```dockerfile
FROM ghcr.io/astral-sh/uv:0.12.18 AS uv
FROM node:22-bookworm AS node
FROM python:3.12-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    git \
    ripgrep \
    && rm -rf /var/lib/apt/lists/*

COPY --from=uv /uv /uvx /bin/
COPY --from=node /usr/local/ /usr/local/

WORKDIR /app

COPY pyproject.toml uv.lock README.md ./
COPY src ./src
RUN uv sync --frozen

COPY package.json package-lock.json ./
RUN npm ci

RUN useradd --create-home --uid 1000 hone \
    && mkdir -p /data \
    && chown -R hone:hone /app /data

USER hone
EXPOSE 8420

CMD ["uv", "run", "--frozen", "hone", "serve"]
```

Do not substitute Debian Bookworm's Node.js 18 package; the copied official Node.js 22 runtime is required by the locked ESLint.

- [ ] **Step 4: Create `deploy_local/docker-compose.yml`**

```yaml
services:
  hone:
    build:
      context: ..
      dockerfile: deploy_local/Dockerfile
    env_file:
      - ../.env
    environment:
      HONE_DATA_DIR: /data
      HONE_REPO_CONFIG: /app/repos.toml
      HONE_HOST: 0.0.0.0
      HONE_PORT: 8420
    ports:
      - "127.0.0.1:${HONE_LOCAL_PORT:-8420}:8420"
    volumes:
      - ..:/app:ro
      - hone_venv:/app/.venv
      - hone_node_modules:/app/node_modules
      - hone_data:/data
    healthcheck:
      test: ["CMD", "curl", "--fail", "--silent", "http://127.0.0.1:8420/health"]
      interval: 5s
      timeout: 3s
      retries: 12
      start_period: 10s

volumes:
  hone_venv:
  hone_node_modules:
  hone_data:
```

- [ ] **Step 5: Validate the rendered Compose configuration without exposing secrets**

Run: `docker compose -f deploy_local/docker-compose.yml config --quiet`

Expected: exit 0 with no output.

Run: `docker compose -f deploy_local/docker-compose.yml config | rg '0.0.0.0|/app:ro|127.0.0.1|HONE_PORT|hone_data'`

Expected: only the intended container bind host, read-only source mount, host-loopback publication, fixed container port, and data volume appear. Do not run unfiltered `config` around other people or logs because it resolves environment values.

- [ ] **Step 6: Build and inspect the actual image**

Run: `docker compose -f deploy_local/docker-compose.yml build hone`

Expected: the build completes using registry access; no proxy connection error occurs.

Run: `docker compose -f deploy_local/docker-compose.yml run --rm --no-deps hone id -un`

Expected: `hone`, proving the runtime uses the non-root account without
relying on a guessed Compose image name.

Run: `docker compose -f deploy_local/docker-compose.yml run --rm --no-deps hone node --version`

Expected: `v22.13.0` or newer.

Run: `docker compose -f deploy_local/docker-compose.yml run --rm --no-deps hone sh -c 'git --version && rg --version | head -n 1 && uv --version'`

Expected: all three runtime prerequisites report versions successfully.

- [ ] **Step 7: Commit the image and service definition**

```bash
git add .dockerignore deploy_local/Dockerfile deploy_local/docker-compose.yml
git commit -m "Add the hone Docker image and Compose service"
```

### Task 3: Worktree start/stop scripts with fake-Docker tests

**Files:**
- Create: `deploy_local/start-worktree`
- Create: `deploy_local/stop-worktree`
- Test: `tests/test_deploy_local.py`

**Interfaces:**
- Consumes: `deploy_local/docker-compose.yml` and repository `.env`.
- Produces: `start-worktree <name>` and `stop-worktree <name>`; valid names match `^[a-z0-9][a-z0-9_-]*$`; project names are `hone-<name>`; start allocates from `8420-8499`.

- [ ] **Step 1: Write failing script behavior tests**

Create `tests/test_deploy_local.py`:

```python
import os
import shutil
import subprocess
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]


def deploy_copy(tmp_path):
    shutil.copytree(REPO_ROOT / "deploy_local", tmp_path / "deploy_local")
    (tmp_path / ".env").write_text("LLM_API_KEY=test\n")
    return tmp_path / "deploy_local"


def fake_runtime(tmp_path, *, docker_ps="", busy_ports="", compose_status=0):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "docker.log"
    (bin_dir / "docker").write_text("""#!/bin/bash
{
    printf 'ARGS=%s\\n' "$*"
    printf 'PROJECT=%s PORT=%s\\n' \
        "$COMPOSE_PROJECT_NAME" "$HONE_LOCAL_PORT"
} >> "$DOCKER_LOG"
if [ "$1" = info ]; then
    exit 0
fi
if [ "$1" = ps ]; then
    printf '%s' "$FAKE_DOCKER_PS"
    exit 0
fi
if [ "$1" = compose ]; then
    exit "${FAKE_DOCKER_COMPOSE_STATUS:-0}"
fi
exit 0
""")
    (bin_dir / "nc").write_text("""#!/bin/bash
if [ "$BUSY_PORTS" = "*" ]; then
    exit 0
fi
case " $BUSY_PORTS " in
    *" $3 "*) exit 0 ;;
esac
exit 1
""")
    for executable in (bin_dir / "docker", bin_dir / "nc"):
        executable.chmod(0o755)
    env = os.environ.copy()
    env.update({
        "PATH": f"{bin_dir}:{env['PATH']}",
        "DOCKER_LOG": str(log),
        "FAKE_DOCKER_PS": docker_ps,
        "BUSY_PORTS": busy_ports,
        "FAKE_DOCKER_COMPOSE_STATUS": str(compose_status),
    })
    return env, log


def run_script(directory, script, name, env):
    return subprocess.run(
        [str(directory / script), name], text=True,
        capture_output=True, env=env, check=False)


def test_start_skips_host_and_container_ports(tmp_path):
    directory = deploy_copy(tmp_path)
    env, log = fake_runtime(
        tmp_path, docker_ps="0.0.0.0:8421->8420/tcp",
        busy_ports="8420")
    result = run_script(directory, "start-worktree", "feature", env)
    assert result.returncode == 0, result.stderr
    assert "http://127.0.0.1:8422/health" in result.stdout
    contents = log.read_text()
    assert "PROJECT=hone-feature PORT=8422" in contents
    assert "up -d --build --wait --wait-timeout 60" in contents


def test_invalid_name_fails_before_docker(tmp_path):
    directory = deploy_copy(tmp_path)
    env, log = fake_runtime(tmp_path)
    result = run_script(directory, "start-worktree", "Feature/bad", env)
    assert result.returncode != 0
    assert "lowercase" in result.stderr
    assert not log.exists()


def test_missing_env_fails_before_docker(tmp_path):
    directory = deploy_copy(tmp_path)
    (directory.parent / ".env").unlink()
    env, log = fake_runtime(tmp_path)
    result = run_script(directory, "start-worktree", "feature", env)
    assert result.returncode != 0
    assert ".env" in result.stderr
    assert not log.exists()


def test_missing_docker_fails_before_compose(tmp_path):
    directory = deploy_copy(tmp_path)
    env, log = fake_runtime(tmp_path)
    (tmp_path / "bin" / "docker").unlink()
    result = run_script(directory, "start-worktree", "feature", env)
    assert result.returncode != 0
    assert "docker" in result.stderr
    assert not log.exists()


def test_unhealthy_start_never_reports_success(tmp_path):
    directory = deploy_copy(tmp_path)
    env, log = fake_runtime(tmp_path, compose_status=1)
    result = run_script(directory, "start-worktree", "feature", env)
    assert result.returncode != 0
    assert "healthy at" not in result.stdout
    assert "logs" in result.stderr


def test_exhausted_ports_fail_without_starting_compose(tmp_path):
    directory = deploy_copy(tmp_path)
    env, log = fake_runtime(tmp_path, busy_ports="*")
    result = run_script(directory, "start-worktree", "feature", env)
    assert result.returncode != 0
    assert "No available ports" in result.stderr
    assert "compose" not in log.read_text()


def test_stop_uses_same_project_and_preserves_volumes(tmp_path):
    directory = deploy_copy(tmp_path)
    env, log = fake_runtime(tmp_path)
    result = run_script(directory, "stop-worktree", "feature", env)
    assert result.returncode == 0, result.stderr
    contents = log.read_text()
    assert "PROJECT=hone-feature" in contents
    assert " stop" in contents
    assert "down" not in contents
```

- [ ] **Step 2: Verify the tests fail for the missing scripts**

Run: `docker compose -f deploy_local/docker-compose.yml run --rm --no-deps hone uv run --frozen pytest tests/test_deploy_local.py -q`

Expected: failures caused by missing `start-worktree` and `stop-worktree`, not syntax errors in the test file.

- [ ] **Step 3: Create `deploy_local/start-worktree`**

```bash
#!/bin/bash
set -euo pipefail

usage() {
    echo "Usage: $0 <worktree-name>" >&2
    exit 2
}

WORKTREE_NAME="${1:-}"
if [[ ! "$WORKTREE_NAME" =~ ^[a-z0-9][a-z0-9_-]*$ ]]; then
    echo "Worktree name must use lowercase letters, digits, '-' or '_'," >&2
    echo "and start with a letter or digit." >&2
    usage
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(dirname "$SCRIPT_DIR")"
COMPOSE_FILE="$SCRIPT_DIR/docker-compose.yml"

if [ ! -f "$PROJECT_ROOT/.env" ]; then
    echo "Missing $PROJECT_ROOT/.env; copy .env.example and configure it." >&2
    exit 1
fi
for command in docker nc; do
    if ! command -v "$command" >/dev/null 2>&1; then
        echo "Required command is not installed: $command" >&2
        exit 1
    fi
done
if ! docker info >/dev/null 2>&1; then
    echo "Docker/Podman is not available." >&2
    exit 1
fi

port_in_use() {
    local port="$1"
    if nc -z 127.0.0.1 "$port" 2>/dev/null; then
        return 0
    fi
    docker ps --format '{{.Ports}}' | grep -q ":${port}->"
}

PORT=8420
while port_in_use "$PORT"; do
    PORT=$((PORT + 1))
    if [ "$PORT" -gt 8499 ]; then
        echo "No available ports in range 8420-8499." >&2
        exit 1
    fi
done

export COMPOSE_PROJECT_NAME="hone-$WORKTREE_NAME"
export HONE_LOCAL_PORT="$PORT"

if ! docker compose -f "$COMPOSE_FILE" \
        up -d --build --wait --wait-timeout 60; then
    docker compose -f "$COMPOSE_FILE" ps || true
    echo "hone failed to become healthy; inspect logs with:" >&2
    echo "  COMPOSE_PROJECT_NAME=$COMPOSE_PROJECT_NAME \\" >&2
    echo "  docker compose -f $COMPOSE_FILE logs" >&2
    exit 1
fi

echo "hone healthy at http://127.0.0.1:$PORT/health"
echo "Stop with: $SCRIPT_DIR/stop-worktree $WORKTREE_NAME"
```

- [ ] **Step 4: Create `deploy_local/stop-worktree`**

```bash
#!/bin/bash
set -euo pipefail

WORKTREE_NAME="${1:-}"
if [[ ! "$WORKTREE_NAME" =~ ^[a-z0-9][a-z0-9_-]*$ ]]; then
    echo "Worktree name must use lowercase letters, digits, '-' or '_'," >&2
    echo "and start with a letter or digit." >&2
    exit 2
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
COMPOSE_FILE="$SCRIPT_DIR/docker-compose.yml"
export COMPOSE_PROJECT_NAME="hone-$WORKTREE_NAME"

if ! docker info >/dev/null 2>&1; then
    echo "Docker/Podman is not available." >&2
    exit 1
fi

# Stop only: mirrors, logs, dependency volumes, and containers all remain.
docker compose -f "$COMPOSE_FILE" stop
```

- [ ] **Step 5: Make the scripts executable and run the focused tests**

```bash
chmod +x deploy_local/start-worktree deploy_local/stop-worktree
docker compose -f deploy_local/docker-compose.yml run --rm --no-deps hone \
  uv run --frozen pytest tests/test_deploy_local.py -q
```

Expected: seven tests pass. If a failure occurs, change the scripts rather than weakening the expected safety behavior.

- [ ] **Step 6: Run the full suite and lint the new Python tests**

Run: `docker compose -f deploy_local/docker-compose.yml run --rm --no-deps hone uv run --frozen pytest`

Expected: all tests pass.

Run: `docker compose -f deploy_local/docker-compose.yml run --rm --no-deps hone uv run --frozen ruff check tests/test_deploy_local.py`

Expected: all checks pass.

- [ ] **Step 7: Commit the scripts and tests**

```bash
git add deploy_local/start-worktree deploy_local/stop-worktree tests/test_deploy_local.py
git commit -m "Add isolated worktree Docker controls"
```

### Task 4: Documentation and real two-worktree verification

**Files:**
- Create: `deploy_local/README.md`
- Modify: `.env.example`
- Modify: `README.md`
- Verify: all files from Tasks 1-3

**Interfaces:**
- Consumes: the scripts, Compose service, and `HONE_HOST` produced above.
- Produces: documented local setup and evidence that two real environments are independent.

- [ ] **Step 1: Document the new host setting in `.env.example`**

Append after `HONE_PORT`:

```dotenv
# Default is loopback-only. Docker overrides this to 0.0.0.0 internally and
# publishes only on host loopback. Do not expose the raw port on a LAN/WAN.
# HONE_HOST=127.0.0.1
```

- [ ] **Step 2: Link local Docker setup from the root README**

Add a `## Local Docker` section immediately before `## Usage`:

```markdown
## Local Docker

`deploy_local/` provides the webhook server, one-off reviews, tests, and Ruff
in isolated per-worktree containers. It requires Docker or Podman with
Compose; host uv and npm are not needed.

    cd deploy_local
    ./start-worktree <feature-name>

See `deploy_local/README.md` for setup, health checks, commands, and volume
retention. Production deployment is unchanged.
```

- [ ] **Step 3: Write `deploy_local/README.md` with exact operational commands**

Include all of the following content, replacing `<name>` only in examples:

````markdown
# Local Docker development

Run hone's server, reviews, tests, and Ruff without host uv or npm. Each
worktree gets its own Compose project, port, dependency volumes, mirrors, and
logs. No per-worktree files are generated.

## Setup

From the repository root:

```bash
cp .env.example .env  # configure LLM and one complete forge group
cd deploy_local
./start-worktree <name>
```

Names use lowercase letters, digits, `-`, or `_`, and start with a letter or
digit. Start prints a loopback health URL using a free port in `8420-8499`.
The script waits for `/health` and fails without printing a success URL.

```bash
curl --fail http://127.0.0.1:<allocated-port>/health
COMPOSE_PROJECT_NAME=hone-<name> docker compose -f docker-compose.yml logs -f
```

## Tests and Ruff

These commands are safe while the server is running:

```bash
COMPOSE_PROJECT_NAME=hone-<name> \
  docker compose -f docker-compose.yml run --rm hone uv run --frozen pytest

COMPOSE_PROJECT_NAME=hone-<name> \
  docker compose -f docker-compose.yml run --rm hone \
  uv run --frozen ruff check src tests
```

## One-off reviews

Stop the webhook service first so two review processes cannot sweep or mutate
the same mirrors concurrently:

```bash
./stop-worktree <name>
COMPOSE_PROJECT_NAME=hone-<name> \
  docker compose -f docker-compose.yml run --rm hone \
  uv run --frozen hone review <pr-url> --dry-run
```

The named data volume preserves mirrors between runs. Omit `--dry-run` only
when the review should post to the forge.

## Stop and retention

```bash
./stop-worktree <name>
```

Stop preserves containers and volumes. Ordinary `down` removes containers and
the project network but still preserves volumes:

```bash
COMPOSE_PROJECT_NAME=hone-<name> docker compose -f docker-compose.yml down
```

`down -v` permanently deletes mirrors, logs, and dependency volumes. Run it
only after an explicit decision to discard that worktree's local data.

## Isolation details

Source is mounted read-only at `/app`. Named volumes isolate `/app/.venv`,
`/app/node_modules`, and `/data`. Docker sets `HONE_HOST=0.0.0.0` internally,
but Compose publishes only on host loopback. Production rsync/systemd
deployment is unchanged.
````

- [ ] **Step 4: Start two real environments and verify health**

Ensure the repository `.env` contains a complete forge group and a webhook
secret so `hone serve` can mount at least one authenticated route. Do not
print the file.

```bash
cd deploy_local
./start-worktree smoke-a
./start-worktree smoke-b
```

Expected: two different allocated ports, each followed by a successful
`curl --fail http://127.0.0.1:<port>/health` returning `{"status":"ok"}`.

Verify the publication address and independent volumes:

```bash
docker ps --filter label=com.docker.compose.project=hone-smoke-a --format '{{.Ports}}'
docker ps --filter label=com.docker.compose.project=hone-smoke-b --format '{{.Ports}}'
docker volume ls --filter label=com.docker.compose.project=hone-smoke-a --format '{{.Name}}'
docker volume ls --filter label=com.docker.compose.project=hone-smoke-b --format '{{.Name}}'
```

Expected: both publications begin with `127.0.0.1`; each project has its own
three volumes for Python dependencies, Node dependencies, and data.

- [ ] **Step 5: Verify source immutability and runtime versions**

```bash
COMPOSE_PROJECT_NAME=hone-smoke-a \
  docker compose -f docker-compose.yml run --rm hone test ! -w /app/pyproject.toml
COMPOSE_PROJECT_NAME=hone-smoke-a \
  docker compose -f docker-compose.yml run --rm hone node --version
```

Expected: the read-only test exits 0 and Node.js is 22.13 or newer.

- [ ] **Step 6: Run all tests and Ruff inside Docker**

```bash
COMPOSE_PROJECT_NAME=hone-smoke-a \
  docker compose -f docker-compose.yml run --rm hone uv run --frozen pytest
COMPOSE_PROJECT_NAME=hone-smoke-a \
  docker compose -f docker-compose.yml run --rm hone \
  uv run --frozen ruff check src tests
```

Expected: every pytest test passes. Ruff must not fail from missing binaries,
mount permissions, or dependency problems. If pre-existing findings from
issue `4b2gwy` remain, report them by name rather than claiming a clean Ruff
run or fixing them in this branch.

- [ ] **Step 7: Stop both environments and verify data remains**

```bash
./stop-worktree smoke-a
./stop-worktree smoke-b
docker volume ls --filter label=com.docker.compose.project=hone-smoke-a --format '{{.Name}}'
docker volume ls --filter label=com.docker.compose.project=hone-smoke-b --format '{{.Name}}'
```

Expected: containers are stopped and all six project-scoped volumes remain.
Do not remove the volumes as part of verification.

- [ ] **Step 8: Commit documentation and verification-ready configuration**

```bash
git add .env.example README.md deploy_local/README.md
git commit -m "Document isolated Docker development"
```
