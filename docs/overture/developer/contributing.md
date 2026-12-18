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
and native builds. Update Python in `.python-version` and the Docker image
together; a new minor version also changes `requires-python` and `uv.lock`.

```sh
uv sync --locked --group dev
uv run python -m scripts.provider_specs   # pinned media server API specs for tests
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
site, then audits every lockfile for known vulnerabilities. Where Docker is
available, it also compares the API with the latest release, as CI does. It
leaves out the end-to-end tests and the container and native builds. `--fix`
first syncs the lockfiles to their manifests (never upgrading), formats and
regenerates contracts. The Git hook runs the quick part on staged changes.

| Task                                           | Command                                                       |
| ---------------------------------------------- | ------------------------------------------------------------- |
| Lint and format Python                         | `uv run ruff check --fix` and `uv run ruff format`            |
| Type-check Python                              | `uv run python -m pyright` and `uv run ty check`              |
| Declared Python dependencies                   | `uv run deptry src`                                           |
| Backend tests and coverage                     | `uv run python -m pytest`                                     |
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
uv run python -m scripts.benchmarks --save before
# make the change
uv run python -m scripts.benchmarks --against before
```

It times the backend workloads in `tests/benchmarks/` (sync, listing, rule
resolution, catalog import, realtime snapshot, startup) with their peak memory
and output size, the frontend work in `frontend/src/test/bench/`, and the
compressed bundle. Results go to `.benchmarks/`; moves under 5% are noise.
`--only backend|frontend|bundle` measures one part and `--scale 0.1` shrinks
the backend workloads. CI never runs them.

### Checking Overture against real media servers

Tests replace the media servers and external services. To check against real
ones, point `scripts.verify` at a synced instance and its servers:

```sh
OVERTURE_API_KEY=key \
PLEX_TOKEN=... JELLYFIN_API_KEY=... EMBY_API_KEY=... \
TMDB_READ_ACCESS_TOKEN=... MDBLIST_API_KEY=... \
  uv run python -m scripts.verify http://localhost:5885 \
  --plex https://plex.local:32400 --jellyfin http://jellyfin.local:8096 \
  --emby http://emby.local:8096 --report verify.md
```

It checks, reporting each failure and carrying on:

- **Through Overture's API**: every field, operator, order, list source and set
  dimension previews in each library; each managed collection's rule matches
  the members its server copies hold; every collection image loads; and each
  copy shows the art and theme Overture holds.
- **Against each server directly**: libraries, items, collections, members,
  values and counts match Overture's. On Plex, a count that differs is
  narrowed to the title the two disagree on. Every server filter, field, sort
  and operator Overture cannot use is listed.
- **Against TMDB, MDBList, Radarr and Sonarr**, when their keys and
  `--radarr`/`--sonarr` are given: charts, lists, search, tags, profiles and
  import lists match what Overture offers. The report names each service left
  unchecked and the variable that would check it.

It is read-only: Overture is reached with an API key, and every other service
only gets GET requests. `--sources sources.json` adds sources to test. With
`--write` it also creates, edits and deletes temporary "zz Overture verify"
collections on each server and reads back how the server kept them. Give
Overture's own address rather than a proxy, which may throttle its many reads.

Add `--speed` to time instead of check. It reads each server as a full sync
does and reports every kind of request by its time and size; one that takes
longer than Overture waits for an answer is a problem. The slowest of each kind
is sent again with other page and batch sizes, several at once, and without
each field, beside the way Overture asks now. Jellyfin looks up each credited
person on their own, so credits also show the time per credit, which compares
servers whose titles credit more or fewer people. Overture's own API is timed, and
TMDB when its token is given. Each comparison takes about 10 seconds;
`--speed 60` gives a slow server more. Run it while the servers are otherwise
idle, and before raising or lowering a page or batch size.

Run it before each release and after changing
`src/overture/services/collections/` or `src/overture/media_servers/`, and turn
each problem it reports into a test.

### Testing the tests

The backend tests run in a random order each time, so one that leans on
another's leftovers fails. `uv run python -m pytest --randomly-seed=last`
repeats the last order. Property tests (Hypothesis in the backend,
fast-check in the frontend) try many inputs; `FUZZ_EXAMPLES=1000` asks for
more.

Mutation testing changes the backend code and checks that a test fails: it
finds tests that run a line but check nothing. It is slow, so run it on what
you changed:

```sh
uv run mutmut run "overture.utils.cron*"     # then: uv run mutmut results
```

A surviving change needs a test that catches it, unless it behaves like the
original or only rewords a message.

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

Repository labels are defined in `.github/labels.json`. Preview changes with
`uv run --locked python -m scripts.sync_labels`; use `--apply` to reconcile
them or `--check` to detect drift.
