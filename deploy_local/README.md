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
