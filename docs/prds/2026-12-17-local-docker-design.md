# Hone local Docker environment

Date: 2026-12-17
Issue: 251by7

## Intent

Add a `deploy_local/` Docker environment for local development, one-off
reviews, tests, and Ruff. The environment must support multiple git
worktrees without port, dependency, mirror, or log collisions, and must not
require host-side uv or npm.

The production rsync/systemd deployment is unchanged. This is a local
runtime, not a replacement production deployment system.

Success means a developer can start an isolated webhook server on an
available host-loopback port, reach `/health`, run the full test suite and
Ruff in Docker, and run a second worktree environment independently.

## Runtime architecture

Use one Docker image and one Compose file, with bind-mounted source and
project-scoped writable volumes. Do not generate per-worktree Compose files.
Compose project names and environment variables already provide the required
isolation.

New files:

- `deploy_local/Dockerfile`
- `deploy_local/docker-compose.yml`
- `deploy_local/start-worktree`
- `deploy_local/stop-worktree`
- `deploy_local/README.md`
- root `.dockerignore`

Application/documentation changes:

- Add a configurable bind host through `HONE_HOST`, defaulting to
  `127.0.0.1`, and use it when starting uvicorn.
- Document `HONE_HOST` in `.env.example`, including the exposure tradeoff.
- Link the local Docker instructions from the root `README.md`.
- Add configuration, server, and script tests.

## Image

Base the image on Python 3.12 and install uv through Astral's official
container image rather than pip. Install the runtime prerequisites hone
already requires: git, ripgrep, curl, Node.js, and npm. Use Node.js 22.13 or
newer from the official Node image because hone's locked ESLint version does
not support Debian Bookworm's default Node.js 18. Install Python dependencies
from `uv.lock` with uv and hone's own Node dependencies from
`package-lock.json` with `npm ci`.

Run the container as a non-root user. Set `PYTHONDONTWRITEBYTECODE=1` and
`PYTHONUNBUFFERED=1`. The default command is `uv run --frozen hone serve`.

The build context is the repository root. `.dockerignore` excludes secrets,
git metadata, worktrees, host dependency directories, caches, local data,
logs, and instance-specific deployment notes.

## Compose service and mounts

Define one `hone` service used for the server and one-off commands.

- Build with context `..` and Dockerfile `deploy_local/Dockerfile`.
- Load the existing repository `.env` through `env_file`; do not create or
  copy a second secrets file.
- Mount the repository at `/app` read-only so source edits are immediately
  visible without allowing container processes to modify hone's source.
- Mount project-scoped named volumes at `/app/.venv`, `/app/node_modules`,
  and `/data`. These isolate dependencies from the host and preserve hone's
  mirrors and logs independently for each worktree.
- Set `HONE_DATA_DIR=/data`, `HONE_REPO_CONFIG=/app/repos.toml`,
  `HONE_HOST=0.0.0.0`, and `HONE_PORT=8420`. The explicit port overrides
  any local `.env` value so it always matches the mapping and health check.
- Publish container port 8420 as
  `127.0.0.1:${HONE_LOCAL_PORT:-8420}:8420`, keeping the raw service off
  non-loopback host interfaces.
- Add a curl-based `/health` check with bounded startup retries.

The source mount is read-only, while the dependency and data mounts are
writable. Commands use `uv run --frozen` so runtime does not rewrite the
lockfile.

## Worktree scripts

`start-worktree <name>`:

1. Validate that the name is non-empty, uses lowercase Compose-safe
   characters, and starts with an alphanumeric character.
2. Check that Docker is available and the repository `.env` exists.
3. Find the first available port in `8420-8499`, considering both host
   listeners and Docker-published ports. Fail clearly when none is free.
4. Export `COMPOSE_PROJECT_NAME=hone-<name>` and
   `HONE_LOCAL_PORT=<allocated-port>`.
5. Build and start the single Compose service with a bounded health wait.
6. Print the health URL and useful log/stop commands only after success.

`stop-worktree <name>` validates the same name and stops
`COMPOSE_PROJECT_NAME=hone-<name>` without removing containers, volumes,
mirrors, or logs.

The scripts derive all names from the worktree argument. They create no
per-worktree files and require no generated-file cleanup.

## Commands

Start and stop from `deploy_local/`:

```bash
./start-worktree <name>
./stop-worktree <name>
```

Run tests or Ruff while the server is either running or stopped:

```bash
COMPOSE_PROJECT_NAME=hone-<name> \
  docker compose -f docker-compose.yml run --rm hone uv run --frozen pytest

COMPOSE_PROJECT_NAME=hone-<name> \
  docker compose -f docker-compose.yml run --rm hone uv run --frozen ruff check src tests
```

Run a one-off review with the same image and persistent mirrors:

```bash
COMPOSE_PROJECT_NAME=hone-<name> \
  docker compose -f docker-compose.yml run --rm hone \
  uv run --frozen hone review <pr-url> --dry-run
```

Stop the webhook service before one-off reviews. Two review processes must
not concurrently sweep or mutate the same mirrors. Tests and Ruff do not use
the persistent review mirrors and may run while the server is active.

Document ordinary `down` and destructive `down -v` separately. Only the
explicit `down -v` command removes mirror/log volumes.

## Failure behavior and security

- Missing Docker, missing `.env`, invalid names, and exhausted ports fail
  before startup with actionable messages.
- Startup uses a bounded health wait and never prints a success message for
  an unhealthy service. On failure, direct the user to Compose status and
  logs.
- `HONE_HOST` remains `127.0.0.1` outside Docker. Docker alone sets
  `0.0.0.0`, and Compose publishes only on host loopback. This preserves the
  existing protection against exposing the unauthenticated request-buffering
  surface on a routable interface.
- The container runs as a non-root user and cannot write the bind-mounted
  source tree.
- Existing review trust boundaries are unchanged: reviewed-repository files
  remain under hone's data worktrees, static checks stay allowlisted, and
  hone's own Node dependencies are separate from reviewed repositories.
- Stopping containers or running `down` preserves volumes. Volume deletion
  always requires an explicit user command.

## Verification

Add automated tests for:

- `HONE_HOST` defaulting to `127.0.0.1` and accepting an explicit override.
- Uvicorn receiving the configured host.
- Script name validation, project naming, port allocation, startup argument
  propagation, health-wait behavior, and stop behavior using a fake Docker
  CLI rather than real containers.

Perform a Docker smoke test:

1. Build the image and start two differently named environments.
2. Verify distinct allocated ports and healthy `/health` responses.
3. Verify project-scoped data, Python dependency, and Node dependency
   volumes.
4. Run the full pytest suite and Ruff inside Docker.
5. Verify the container cannot write the source mount.
6. Stop both environments without deleting their volumes.

No live forge review is required for acceptance; webhook signature and review
behavior already have offline tests. Production deployment is out of scope.
