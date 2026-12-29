---
sidebar_position: 3
title: Generated files
description: What is generated, from what, and the command that regenerates it.
---

# Generated files

- **API contracts.** After changing endpoints, schemas, WebSocket events or
  setting defaults, run `uv run python -m scripts.contracts`. It regenerates
  `openapi/overture.json` and `frontend/src/generated/`; commit them with your
  change. `bun run lint:openapi` in `frontend/` lints the description with
  Redocly's recommended rules (`openapi/redocly.yaml`); an exception is
  listed, with why, in `openapi/.redocly.lint-ignore.yaml`. The same command
  writes the tables of
  [Collection capabilities](../reference/collections.mdx) from the criteria,
  orders, lists and sets in code.
- **Provider specs.** `scripts/provider_specs.py` pins the Plex, Jellyfin, Emby
  and Mediux API specs by version and digest. A changed upstream spec fails
  until you review it and update the pin.
- **OvertureDB contract.** Edit it in `../OvertureDB/schema/`, then copy it
  here with `uv run python -m scripts.catalog_contract ../OvertureDB`. CI
  fails while the copy differs.
- **Database migrations.** After changing a model in `src/overture/db/models/`,
  run `uv run alembic revision --autogenerate -m "<summary>"` and review it;
  see [Database migrations](architecture.md#database-migrations).
- **Brand assets.** The repository owner regenerates them; see
  [MAINTAINING.md](https://github.com/AutoGitr/Overture/blob/main/.github/MAINTAINING.md#brand-assets).
- **Agent skills.** `uv run python -m scripts.sync_skills` installs the skills
  listed in `.agents/skills.json`; skills an installed package ships are copied
  from it and git-ignored, so run it again after a dependency update.
- **Native archive.** Build it with
  `docker buildx build --platform linux/amd64 --target native-artifact --output type=local,dest=dist .`
  (or `--platform linux/arm64` for `linux-arm64`). CI builds both
  architectures and tests each on the oldest and newest supported Ubuntu and
  Debian with `packaging/linux/test.sh`.
