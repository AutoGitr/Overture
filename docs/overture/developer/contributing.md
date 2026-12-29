---
sidebar_position: 1
title: Contributing
description: Setting up a development environment and running the checks.
---

# Contributing

Overture is a FastAPI backend (`src/overture/`, tested in `tests/`) with a
Svelte frontend (`frontend/`); see [Architecture](architecture.md). To share
artwork and theme selections, contribute to
[OvertureDB](/overturedb/contributing) instead.

Always migrate stored data. Settings and the API follow
[Semantic Versioning](https://semver.org/): before 1.0 a better design may
break them when the changelog says what to do, and from 1.0 a break waits for a
major version.

Every statement and branch of the backend and the frontend is covered by a
test, and the checks fail below 100%. Remove code that no input can reach
instead of excluding it.

## Setup

Install the exact versions the project pins: Python in `.python-version`,
[uv](https://docs.astral.sh/uv/) as `required-version` in `pyproject.toml`,
and [Bun](https://bun.sh) as `packageManager` in `frontend/package.json`;
CI and the container build use the same. Docker is needed only for container
and native builds and for the checks against real media servers;
[rootless Docker](https://docs.docker.com/engine/security/rootless/) works too.
Update Python in `.python-version` and the Docker image
together; a new minor version also changes `requires-python` and `uv.lock`.

```sh
uv sync --locked --group dev
uv run python -m scripts.provider_specs   # pinned provider API specs for tests
(cd frontend && bun install --frozen-lockfile)
uv run python -m scripts.sync_skills      # agent skills the installed packages ship
git config core.hooksPath .githooks       # quick checks on every commit
```

Run the backend with a local settings file. After `setup`, add an absolute
`OVERTURE_CONFIG_DIR` line to it:

```sh
uv run overture setup --config-file ./config/overture.env
uv run overture serve --config-file ./config/overture.env
cd frontend && bun run dev                # Vite with hot reload on :5173
```

`bun run build` writes the web interface into `src/overture/frontend/`, where
the backend serves it from.

## Checks

Before committing, run:

```sh
bash scripts/pre-commit-check.sh
```

It runs what CI runs on the changed files: lockfiles, generated files,
formatting, lint, types, tests with 100% coverage, builds and the documentation
site. Where Docker is available, it also compares the API with the latest
release, as CI does. It leaves out the end-to-end tests and the container and
native builds. `--fix` first syncs the lockfiles to their manifests (never
upgrading), formats and regenerates contracts. The Git hook runs the quick part on staged changes.

| Task                                           | Command                                                       |
| ---------------------------------------------- | ------------------------------------------------------------- |
| Lint and format Python                         | `uv run ruff check --fix` and `uv run ruff format`            |
| Type-check Python                              | `uv run python -m pyright` and `uv run ty check`              |
| Declared Python dependencies                   | `uv run deptry src`                                           |
| Backend tests                                  | `uv run python -m pytest -n auto -m "not serial" --cov`       |
| Speed, memory and concurrency tests            | `uv run python -m pytest -m serial`                           |
| Frontend checks, in `frontend/`                | `bun run format:fix`, `typecheck`, `lint`, `test:unit`        |
| End-to-end tests, in `frontend/`               | `bun run test:e2e`, and `test:oidc` for sign-in               |
| Import rules and bundle budget, in `frontend/` | `bun run lint:deps`, and `bun run check:bundle` after a build |
| Duplicated and unused code, in `frontend/`     | `bun run lint:duplication` and `bun run lint:unused`          |
| Documentation, in `docs/`                      | `bun run ci`; see [Documentation](documentation.md)           |

After changing endpoints, schemas, models, the catalog contract or the brand,
regenerate what follows from them; [Generated files](generated-files.md) says
how.

Drift checks fail on a rule, mapping or component written twice: reuse the
existing one they name, or say in the check why the two differ. After an intended layout change, refresh screenshots
with `bun run test:e2e -- --update-snapshots`.

### Measuring speed and size

The checks' budgets catch large regressions. To measure a change, compare
before and after on the same machine:

```sh
uv run pytest tests/benchmarks -p no:xdist --benchmark-save=before
# make the change
uv run pytest tests/benchmarks -p no:xdist --benchmark-compare
```

The backend workloads are sync, listing, rule resolution, catalog import,
realtime snapshot and startup; their peak memory and output size are in the
saved run's `extra_info`. `OVERTURE_BENCHMARK_SCALE=0.1` shrinks them. In
`frontend/`, `bunx vitest bench` times the frontend's work and
`bun run check:bundle` measures the built bundle. CI runs only the last.

### Checking Overture against real media servers

Tests replace the media servers. CI also uses Overture with real ones, each new
and thrown away afterwards. The same runs on your computer with Docker, for one
server or several, once the frontend is built:

```sh
(cd frontend && bun run build)
uv run python -m scripts.verify containers jellyfin   # or emby, or plex
uv run python -m scripts.verify containers jellyfin emby
```

It generates a small library of made-up titles, sets each server up, starts this
checkout's Overture and works through what people do:

- **Collections** are created across libraries, changed, filled with more
  members than one request holds, deleted on a server and made again. On Plex
  the same is done with a smart collection.
- **Art and themes** are sent to a collection and a title. A stand-in for
  yt-dlp makes the theme, so nothing depends on YouTube.
- **A second sync** finds and changes nothing.
- **A server that is down** during a sync leaves the others up to date, is named
  as behind, and catches up once it is back. This needs two servers.

Each step reads the server itself back. Then Overture's own client of each
server and the checks below run too. The report and every log are in
`.verify/`. The images are pinned in `scripts/verify/compose.yaml`; Plex needs
no account, as a proxy beside it leaves out the token it would refuse. A Plex
without an account has no Home to show collections on, so their visibility is
not checked.

Real libraries vary more than a generated one. To read a synced instance and
its servers, without changing either:

```sh
OVERTURE_API_KEY=key PLEX_TOKEN=... JELLYFIN_API_KEY=... EMBY_API_KEY=... \
  uv run python -m scripts.verify address http://localhost:5885 \
  --plex https://plex.local:32400 --jellyfin http://jellyfin.local:8096 \
  --emby http://emby.local:8096 --report verify.md
```

It checks, reporting each failure and carrying on:

- **Libraries, items and collections** Overture lists are the ones each server
  holds, with the server's members, titles, art and themes.
- **Fields**: every field and operator previews in each library. Where Overture
  and Plex can both test a condition, they must select as many titles.
  Jellyfin's and Emby's own filters must list and count the same.
- **Collections**: each managed collection's rule selects as many titles as its
  server copies hold.

A server that is not given, or one of several of its kind, is checked through
Overture alone. Give Overture's own address rather than a proxy, which may
throttle its many reads. Turn each problem either command reports into a test.

### Testing the tests

The backend tests run in a random order each time, so one that leans on
another's leftovers fails. `uv run python -m pytest --randomly-seed=last`
repeats the last order. Property tests (Hypothesis in the backend,
fast-check in the frontend) try many inputs; `FUZZ_EXAMPLES=1000` asks for
more.

Mutation testing changes the backend code and checks that a test fails: it
finds tests that run a line but check nothing. No scheduled job runs it,
because each surviving change needs a decision. Run it on the modules you
changed:

```sh
uv run mutmut run "overture.utils.cron*"
uv run mutmut results | grep survived
uv run mutmut show overture.utils.cron.x_next_run_after__mutmut_1   # one change
```

The first run takes a few minutes longer, as it records which tests reach
which function in `mutants/`; delete that folder to start afresh.

A surviving change needs a test that catches it, or shows code nothing
needs. Leave one that behaves like the original, only rewords a message, or
only makes the same answer slower. Do not write a test that repeats the code
or its wording to catch it.

## Dependencies

Add a dependency only when it is clearly needed. Pin the exact version, check
that its license fits, and add it to `licenses/THIRD_PARTY_NOTICES.md`.

## Pull requests

- Branch names start with `feat/`, `fix/`, `refactor/`, `chore/`, `ci/` or
  `docs/`.
- Titles follow [Conventional Commits](https://www.conventionalcommits.org/),
  such as `fix(sync): keep seasons of unconnected shows`; the squash commit
  uses the title.
- The description says what changed and why, and names an issue it closes as
  `Fixes #123`. GitHub fills it from a single commit's message, so write that
  there.
- Update these docs when behaviour changes, and the README's feature list
  when a feature is added or removed; see [Documentation](documentation.md).
- Add changes users notice under `## Unreleased` in
  [CHANGELOG.md](https://github.com/AutoGitr/Overture/blob/main/.github/CHANGELOG.md)
  as `- **Area:** What changed.`, under 🚨 Breaking Changes, 🫥 Deprecated
  Changes, 🔒 Security, 🚀 Features, 🌟 Enhancements, 🐛 Bug fixes or
  📚 Documentation. An incompatible API change needs an `**API:**` line under
  🚨 Breaking Changes saying what a client must change. The section becomes
  the release notes.
- Leave out credentials and private media details. Report vulnerabilities as
  described under [Support](../support.md#security).
