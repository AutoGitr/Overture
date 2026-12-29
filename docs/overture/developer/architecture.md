---
sidebar_position: 2
title: Architecture
description: How the backend and frontend are laid out, and the rules the tests enforce.
---

# Architecture

Overture is one container or service: a FastAPI backend that serves the built
Svelte web interface, keeps its state in a SQLite database and writes artwork
and themes into the media folders. It talks to any number of media servers, to TMDB,
MDBList, Radarr and Sonarr when their keys are set, and downloads the
OvertureDB catalog from GitHub Pages.

```mermaid
flowchart LR
  Browser["Web interface (Svelte)"] -- REST, WebSocket --> API["FastAPI routers"]
  API --> Services
  Services --> Repositories --> DB[("SQLite")]
  Services --> Media["Media folders"]
  Services --> Server["Plex / Jellyfin / Emby"]
  Services --> Ext["TMDB, MDBList, Radarr, Sonarr, YouTube"]
  Services --> Catalog["OvertureDB catalog"]
```

The rules for writing code, and how this repository and OvertureDB fit
together, are in [AGENTS.md](https://github.com/AutoGitr/Overture/blob/main/AGENTS.md);
this page describes how the parts work.

## Backend layers

- `routers/` parse and authorise a request and never open a session.
- `services/` own the rules. `runtime.py` builds them and is the only place
  that wires services together. A feature package with several parts
  (`collections/`, `art/`) keeps each responsibility in its own class; its
  service class only assembles them, and routers depend on the one part they
  call. Code several features share sits in a package below them, such as
  `items/`, `collection_policy/` and `storage/`.
- Features queue and cancel downloads through `DownloadQueue`, which lives in
  memory: what a stop interrupts, the next Assets run finds missing.
  `DownloadRunner` runs them, writing a title's files to its folder and sending
  a collection's to its servers.
- `repositories/` run queries against the session they are given; they never
  commit.
- `db/models/` hold the tables, `schemas/` the API contracts and
  `ws/events.py` the registry of WebSocket events. Schemas are plain
  contracts: services read rows into them.
- Services know nothing of HTTP. A file or image they serve is a `ServedFile`
  or `ServedBytes` (`services/served.py`) that says how long a browser may
  keep it, and `web/served.py` turns it into a response.
- `dependencies.py` hands routers the services `runtime.py` built; routers
  never reach the database, the job slots or a client directly. `web/` holds
  the HTTP layer around them: browser security, request logging, request
  priority and serving files.
- `domain.py` names the values every layer shares, and `collection_rules/`
  the criteria fields and formats a collection is read and written by.

Each layer imports only the layers below it, lowest first:

1. `catalog_contract`, `domain`, `utils`, `collection_rules`, `config`
2. `db`, `repositories`, `schemas`
3. `integrations`, `media_servers`, `ws`, `jobs`
4. `services`
5. `runtime`, which builds the services
6. `web`, `dependencies`, `routers`
7. `main` and `cli`, which start the app

`tests/test_architecture/test_layers.py` holds the exact edges.

### Media servers

- `media_servers/` adapts Plex, Jellyfin and Emby behind one provider
  interface. `ProviderRegistry` holds a provider for each server in
  `MEDIA_SERVERS`, the lead first, and finds the one for a library.
- The `media_servers` table numbers each server; `MediaServerRoster` matches
  the configured servers to their rows at start, by name and by type and
  address, so a rename or a server's return keeps its data.
- Library IDs are `<server>:<key>`, so every library names its server. A
  title is one `media_items` row; `media_item_copies` and `season_copies`
  hold each server's item ID, library and own facts (labels, play state).
  The lead copy, on the first configured server that lists the title, gives
  the title's metadata.
- A managed collection keeps one part per server library
  (`collection_libraries`); what a kind of server cannot keep, such as a
  smart filter off Plex, falls back on that server's parts only.

### Transactions and side effects

- No write transaction makes a network call, reads or writes a file, or
  hashes. Blocking work runs with `owned_thread`.
- Asset locks (`AssetStorage.asset_locks`) are taken before opening a write
  session, never inside one, and held only around work that must not overlap
  on the same item or collection.
- Media folders change only through
  `services/storage/media_files.py`, which checks each write, rename and
  delete first. `test_homes.py` keeps every other file change in folders
  Overture owns.

### Failures

- Code raises a kind from `utils/errors.py` that says what went wrong, such as
  `NotFoundError` or `ConflictError`, with a message the user may read. A
  module whose callers tell its failures apart subclasses a kind. Only
  `routers/errors.py` gives a kind its HTTP status.
- Whoever calls a library or another service translates its errors there, with
  `raise … from exc`, so nothing above it knows which library was used.
- Catch only what can be acted on. Anything that is not an expected failure is
  a defect: it is logged with its traceback where the request
  (`RequestLogging`) or the run (`JobSlot`) ends, and shown only as an
  unexpected error.
- A run goes on past a step that fails by awaiting it through
  `attempt` in `utils/failures.py`. Cancellation always goes through.

## Frontend layout

- `src/generated/` holds the generated contracts from the OpenAPI description
  and WebSocket events; it is never edited by hand. The frontend talks to the
  backend only through the REST client and query helpers in `lib/rest/`;
  `lib/realtime/` applies WebSocket events to the cache and stores.
- Each folder of `lib/` imports only those before it:
  1. `utils/`: pure helpers, which import nothing else of the app.
  2. `rest/`: the REST client, query helpers and the URLs the browser loads.
  3. `stores/` and `router/routes.ts`: client state, and what is open.
  4. `realtime/`: applies WebSocket events to the cache and stores.
  5. `features/`: what a feature does across the cache, stores and routes,
     such as an editor's `.svelte.ts` class or a bulk action.
  6. `auth/`, then the views: `router/pages/`, `components/` and `popups/`.
- `utils/`, `features/` and `components/` group by feature, with the controls
  every feature uses in `lib/components/ui/`. `src/test/` mirrors `src/`.

## Types

Python passes strict Pyright and ty with every rule on but those
`pyproject.toml` turns off, each for the reason beside it; the frontend passes
strict TypeScript. Pyright alone checks what a Pydantic model is built with,
import cycles and attributes never set; ty alone reports an `Any` returned as a
declared type and a name its class shadows. The checks refuse casts outside
tests and released migrations, and `Any` in a signature outside tests and the
release scripts; each remaining exception says why on its line. Stubs for
untyped packages are in `typings/`.

## Guards

These tests fail when a change costs more or reaches across a layer:

- `tests/conftest.py` fails any test that makes a network request, starts
  blocking work or takes an asset lock inside a write transaction.
- `tests/test_architecture/test_layers.py` holds which layer may import which,
  that every module has a layer, that neither the layers nor the packages
  within a layer form a cycle, that no allowed edge goes unused, that only
  services open transactions, that each framework (FastAPI, Starlette,
  SQLAlchemy, Uvicorn, Alembic) stays in its layers, that schemas reach the
  database only for shared table bases, and that the tests are laid out by
  layer without importing each other.
- `tests/test_architecture/test_homes.py` holds where each low-level concern,
  such as hashing or file changes, may be used directly.
- `tests/test_architecture/test_workloads.py` and `test_route_costs.py`
  measure statements, ORM entities and write size. An operation costs the same
  at twice the titles, and reads no large table end to end.
- `tests/test_release/test_capacity.py` holds time, memory and event-loop
  budgets.
- `frontend/.dependency-cruiser.mjs` holds the frontend's layer order, that
  `utils/` never reaches the server or the query cache, that a module shared
  by several features uses none of their folders, that every import resolves
  and that the app never imports tests; `src/test/architecture/layers.test.ts`
  that feature folders import each other in one direction;
  `frontend/scripts/check-bundle.ts` its download budget, and
  `src/test/e2e/performance.spec.ts` how long a large library may block the
  page, on a computer and a phone.

## Database migrations

A model change is autogenerated at head and reviewed. Migrations run at start,
after a backup.
