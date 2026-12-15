# ADR 0001: Keep Farside independently buildable

- **Status:** accepted for UI-001
- **Date:** 2026-11-24

## Context

Farside is intended to remain a standalone remote-browser frontend. It needs its own install/build boundary and must not rely on another application or private deployment details.

## Decision

Use a local React, TypeScript, and Vite app with an app-owned package manifest, lockfile, fixtures, tokens, and adapter contract. Keep demo fixtures development-only. Production shows an explicit unavailable-service state until a reviewed backend adapter exists. The demo adapter accepts only bundled synthetic pages and never fetches user-entered destinations.

## Consequences

- Farside can be cloned and built from this directory alone.
- UI mock behavior cannot be mistaken for a working browser session.
- Some future session and privacy workflows remain intentionally unavailable in this wave.
