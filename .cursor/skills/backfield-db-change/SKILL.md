---
name: backfield-db-change
description: Review and implement Backfield database changes. Use when editing SQLModel models, Alembic migrations, encrypted secrets, or DB-facing API and worker code.
---

# Backfield DB Change

## Quick Start

1. Read `docs/architecture/database.md`, `docs/operations/migrations.md`, and the relevant runtime-configuration or deployment section.
2. Inspect the owning models in `packages/backfield-db/src/backfield_db/`. Tables are grouped by
   prefix: `tenancy_models.py`, `stylebook_models.py`, `ai_models.py`, `substrate_models.py`,
   `agate_models.py`, and `event_models.py`, plus a few single-table `*_models.py` modules. New
   models are exported from `backfield_db/__init__.py` and imported in `alembic/env.py`.
3. Check affected API and worker call sites for naming or contract drift.
4. Treat indexing decisions as part of the change, not an afterthought.
5. Update database docs when schema behavior changes.

## Checklist

- [ ] Table names use the owning app prefix.
- [ ] Models, migrations, and docs agree on names and behavior; after `make migrate-host`,
  `make migrate-check` reports no drift (see `docs/operations/migrations.md`).
- [ ] Expected lookup, join, and filter paths have an intentional indexing decision.
- [ ] API and worker code stay aligned with the DB contract.
- [ ] `make lint` and `make test` pass.
- [ ] Run `make smoke` when the change affects runtime flow.
