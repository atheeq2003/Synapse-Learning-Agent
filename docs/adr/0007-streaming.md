# ADR 0007: Streaming with SSE: map via Redis Streams, chat from the API

- **Status:** Accepted
- **Date:** 2026-11-29

## Context

The map must show its first node within 3 s (p95) and grow live, and a dropped connection must
resume without duplicate nodes. Tutor replies must show their first token within 2 s.

## Decision

- Both streams use Server-Sent Events.
- **Map:**
  - A worker builds each new base map and appends every accepted node and edge to a Redis Stream
    for that build.
  - The API's SSE endpoint reads that stream and adds the user's state and visibility. It uses
    the stream entry id as the SSE id, so `Last-Event-ID` resumes at the right place.
  - Only one build runs per map, with a lease. Cached maps stream straight from Postgres.
  - The first byte goes out at once, then a ping every 15 s.
- **Chat:** the LLM call runs inside the API request. The assistant message row is created first
  and then marked complete or failed. Retry continues the same message.
- Events have fixed names (`map.node`, `msg.delta`, ...) and a schema version `v`.
- Calibration runs while the map streams and changes only what is shown.
- Offline, the composer and check submits are disabled; nothing is queued.

## Consequences

- An API restart does not lose a map build, and reconnects never duplicate nodes.
- Chat has no queue delay, but a reply stops if its API instance stops; retry recovers it.

## Alternatives considered

- **WebSockets:** a two-way channel is not needed, and it is harder to proxy.
- **Building the map in the API process:** the build would be lost on restart, and a second user
  could not share it.
