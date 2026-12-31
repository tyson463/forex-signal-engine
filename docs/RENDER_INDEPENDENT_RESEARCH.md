# Render independent M15 research path

The Render Forex API can queue the independent research runner without using the
broker-history research path.

## Entry points

- `POST /research/independent` queues one independent M15 tournament.
- `GET /research/independent/{job_id}` reads its durable status and final report.
- Both endpoints require the existing `X-Start-Key` authorization header.

## Safety and cost controls

- The existing database runtime switch must already be disabled
  (`research_runtime_control.enabled = false`). The endpoint never changes it.
- Render has its own queue, claim/recovery path, and PostgreSQL one-shot
  advisory lock. It does not claim Termux jobs or legacy broker-history jobs.
- Render persists to `render_independent_research_jobs`,
  `render_independent_research_samples`, and
  `render_independent_satan_outcomes`. Termux retains its separate
  `research_tournament_jobs`, `research_supervised_samples`, and
  `research_satan_outcomes` tables.
- Both engines share only the imported M15 input tables as read-only research
  inputs. Job state, samples, SATAN outcomes, and final reports are not shared.
- The Render runner is a separate entry point with the same source-level
  orchestration, report keys, SATAN persistence logic, and shared
  `research_pipeline.run_research_tournament` as the Termux runner. Parity
  tests guard those contracts; the execution locks are distinct.
- The runner reads only previously imported `research_market_candles` M15
  rows. It does not download market data or call cTrader.
- The runner keeps the 11-pair, spread, source, provenance, and history gates.
- The existing research pipeline is reused, including strategy/specialist
  evaluation, chronological holdouts, conditional switching replay, supervised
  evaluation, and SATAN research outcome persistence.
- The result is explicitly research-only; no broker order route is called.
- If Render restarts during an independent tournament, the stale job is marked
  failed and is **not automatically requeued**. A new expensive calculation
  requires a new explicit request.
- Normal broker-history research jobs retain their existing runtime-switch
  semantics and recovery behavior.

## Deployment and operation

This path is code-only until the transfer PR is reviewed and merged. It does
not trigger a research job, alter Render service configuration, or deploy.
After deployment and billing restoration, inspect health and the runtime
switch first. Queue a run only after the operator explicitly authorizes it.

## Image delivery to the current Render v2 service

The current `forex-signal-engine-v2` Render service is image-backed and uses
`ghcr.io/tyson463/forex-signal-engine:latest`. The
`.github/workflows/publish-forex-image.yml` workflow builds and pushes that
image only after a commit reaches `main`; the v2 service has image auto-deploy
enabled. No image is built or pushed by this draft branch, and no Render service
settings are changed here.

The separate legacy `forex-signal-engine` service is Git-backed and remains
untouched. Confirm which service should be resumed before changing any service
settings or allowing a production deployment.
