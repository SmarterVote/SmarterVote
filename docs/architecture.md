# SmarterVote Architecture

SmarterVote has one production API surface: `services/races-api`. The older `pipeline_client` FastAPI app is retained for local development only. Production race research runs on the continuous local Docker worker by default (`PIPELINE_DEFAULT_RUNNER=local` in `infra/races-api.tf`); the same worker is also deployed as an optional one-shot Cloud Run Job, selected per request with `runner=cloud_run`.

## Ownership

| Area                | Path                                         | Role                                                             |
| ------------------- | -------------------------------------------- | ---------------------------------------------------------------- |
| Web app             | `web/`                                       | SvelteKit admin and public UI                                    |
| Marketing design system | `design-system/`                         | React components and tokens for Claude-generated marketing assets; not deployed with the web app |
| Production API      | `services/races-api/`                        | Public race reads, admin queue/run/draft/publish APIs, analytics |
| Pipeline worker     | `pipeline_client/worker.py`                  | Cloud Run Job and local Docker entry point                       |
| Queue execution     | `pipeline_client/backend/queue_processor.py` | Shared leases, execution, and terminal state for both runners    |
| Agent orchestration | `pipeline_client/backend/handlers/agent.py`  | Shared `AgentHandler` wrapper                                    |
| Agent research      | `pipeline_client/agent/`                     | Multi-phase AI research implementation                           |
| Shared schema       | `shared/models.py`                           | RaceJSON/Pydantic models shared by agent and APIs                |
| Local dev API       | `pipeline_client/backend/main.py`            | Local-only FastAPI app for in-process agent debugging            |
| Infrastructure      | `infra/`                                     | Terraform for GCP services                                       |

## Production Flow

```text
Admin dashboard
  -> Dashboard for traffic, health, queue state, and run drilldowns
  -> races-api POST /api/races/queue or POST /api/races/{race_id}/run
  -> Firestore pipeline_queue document (`runner=local` by default)
  -> runner=local: the long-lived Docker worker polls and claims the item
     runner=cloud_run: races-api starts pipeline-job with a QUEUE_ITEM_ID override
  -> pipeline_client.worker execution (continuous or one-shot)
  -> atomic queue lease + heartbeat
  -> AgentHandler.handle()
  -> pipeline_client.agent.run_agent()
  -> GCS drafts/{race_id}.json
  -> Firestore races/{race_id} catalog metadata refresh
  -> races-api publish endpoint
  -> GCS races/{race_id}.json & central races/summaries.json
  -> Firestore races/{race_id} published catalog refresh
  -> Cloudflare deploy copies published JSON into the static site build
  -> public read from Cloudflare Pages static assets
```

Queue documents should contain:

- `id`
- `race_id`
- `run_id`
- `status`
- `options`
- `is_continuation`
- `runner` (`cloud_run` or `local`)
- `created_at`

Each queue item maps to one logical `pipeline_runs/{run_id}` record. The default
`runner=local` items are claimed by the continuous Docker worker; a `runner=cloud_run`
item maps to one Cloud Run Job execution. Both use the identical queue processor.
The worker renews a Firestore lease while active; expired leases can be reclaimed
safely. Logs live under `pipeline_runs/{run_id}/logs`.

## Admin API Surface

The admin dashboard should target `services/races-api`.

| Method | Path                                                        | Purpose                                          |
| ------ | ----------------------------------------------------------- | ------------------------------------------------ |
| GET    | `/steps`                                                    | List configured pipeline steps and weights       |
| GET    | `/api/races`                                                | List Firestore race records                      |
| GET    | `/api/races/{race_id}`                                      | Get one Firestore race record                    |
| DELETE | `/api/races/{race_id}`                                      | Delete race record and associated GCS JSON       |
| POST   | `/api/races/queue`                                          | Queue one or more races                          |
| POST   | `/api/races/recheck`                                        | Reconcile one page of race records (`?limit=50` default, `?cursor=` to continue) |
| POST   | `/api/races/repair-plan`                                    | Build bounded repair plans from draft-or-published RaceJSON |
| POST   | `/api/races/asset-audit`                                    | Probe race asset URLs; optionally persist results |
| POST   | `/api/races/{race_id}/run`                                  | Queue a single race                              |
| POST   | `/api/races/{race_id}/cancel`                               | Cancel queued/running race                       |
| POST   | `/api/races/{race_id}/recheck`                              | Reconcile status from Firestore/GCS              |
| GET    | `/runs`                                                     | List recent pipeline runs                        |
| GET    | `/runs/active`                                              | List currently pending/running runs              |
| POST   | `/runs/reconcile`                                           | Persist stale/superseded run reconciliation      |
| GET    | `/runs/{run_id}`                                            | Get run details                                  |
| GET    | `/runs/{run_id}/logs`                                       | Get run logs (`?cursor=` forward page; `?tail=true&limit=N` newest N, one bounded read) |
| GET    | `/runs/{run_id}/diagnostics`                                | Export sanitized run diagnostics                  |
| DELETE | `/runs`                                                     | Prune terminal pipeline runs                     |
| POST   | `/runs/{run_id}/cancel`                                     | Cancel an active run (409 if already finished)   |
| DELETE | `/runs/{run_id}`                                            | Cancel or delete a run (`?cancel_only=true` never deletes) |
| GET    | `/api/queue`                                                | List queue items (also the queue-backlog scheduler, see below) |
| POST   | `/api/queue/reconcile`                                      | Persist queue state from authoritative runs      |
| DELETE | `/api/queue/{item_id}`                                      | Cancel/remove a queue item                       |
| DELETE | `/api/queue/finished`                                       | Clear completed/failed/cancelled queue items     |
| DELETE | `/api/queue/pending`                                        | Cancel pending queue items                       |
| GET    | `/api/races/drafts`                                         | List draft race summaries                        |
| DELETE | `/api/races/{race_id}/draft`                                | Delete draft JSON                                |
| POST   | `/api/races/{race_id}/publish`                              | Publish a race                                   |
| POST   | `/api/races/{race_id}/unpublish`                            | Unpublish a race                                 |
| POST   | `/api/races/publish`                                        | Batch publish drafts                             |
| GET    | `/api/research/manifest`                                    | Authoritative 2026 race/event coverage manifest |
| GET    | `/api/research/status`                                      | Provenance-safe research status and spend        |
| GET    | `/api/research/checkpoints/{race_id}`                       | Read official result checkpoint                 |
| PUT    | `/api/research/checkpoints/{race_id}`                       | Record official result evidence                 |
| POST   | `/api/results/publish`                                      | Publish only the checked result block from drafts |
| GET    | `/public/results`                                           | Public results file, cached at the Cloudflare edge |
| GET    | `/public/forecast-live`                                     | Chamber projection with called races counted as certain; edge-cached like results |
| GET    | `/api/races/{race_id}/data?draft=true`                      | Get draft or published JSON                      |
| GET    | `/api/races/{race_id}/versions`                             | List retired versions                            |
| GET    | `/api/races/{race_id}/versions/{filename}`                  | Read a retired version JSON file                 |
| POST   | `/api/races/{race_id}/versions/{filename}/restore`          | Restore a retired version as the active draft    |
| GET    | `/api/races/{race_id}/runs`                                 | List run history for one race                    |
| GET    | `/api/races/{race_id}/runs/{run_id}`                        | Get one race run                                 |
| DELETE | `/api/races/{race_id}/runs/{run_id}`                        | Cancel or delete one race run                    |
| GET    | `/api/races/chamber_forecasts/draft`                        | Get chamber forecast draft JSON                  |
| POST   | `/api/races/chamber_forecasts/generate`                     | Generate chamber forecast draft from race data   |
| POST   | `/api/races/chamber_forecasts/publish`                      | Publish chamber forecast draft                   |
| GET    | `/pipeline/metrics`                                         | Get pipeline metrics                             |
| GET    | `/pipeline/metrics/summary`                                 | Get summarized pipeline metrics                  |
| GET    | `/pipeline/gcp-costs`                                       | GCP spend by service from the Cloud Billing export |
| POST   | `/cache/clear`                                              | Clear the races API in-memory public data cache  |
| GET    | `/analytics/overview`                                       | Races API request analytics summary              |
| GET    | `/analytics/traffic`                                        | Cloudflare static-site traffic summary           |
| GET    | `/analytics/races`                                          | Races API request counts by race                 |
| GET    | `/analytics/timeseries`                                     | Races API request counts over time               |

Legacy admin aliases were removed; frontend code should use the routes above.

Run, queue, and race-catalog GET endpoints are read-only projections. Stale run
and queue state is persisted only through the explicit `/runs/reconcile` and
`/api/queue/reconcile` POST endpoints. Run writers maintain a canonical
`activity_at` timestamp so recent views use one indexed Firestore query; the
API retains a bounded legacy fallback for older records, consulted only when the
canonical page is short and cached briefly (that legacy set can no longer grow).
The admin Runs tab polls a 50-run page and fetches the 500-run window only on an
explicit "Load more" (or the first history filter over a truncated page).

Cancel writes (`/runs/{run_id}/cancel`, `/api/races/{race_id}/cancel`, the queue
cancel endpoints) carry a Firestore `last_update_time` precondition: if the run
finished between read and write the API re-reads and answers 409 rather than
overwriting it. A cancelled race returns to `published`/`draft` when it has those
copies, else `cancelled` (or `idle` for a withdrawn pending item). The MCP
`cancel_run` tool uses the non-destructive cancel endpoint; deleting history is
the separate, explicit `delete_finished_run` tool.

The admin race list is intentionally Firestore-catalog-first. It should not enumerate GCS blobs or fetch per-race
JSON on the hot path; draft/published filter state, candidate counts, grades, and freshness all come from the
`races/{race_id}` catalog document.

Initial population is handled by the existing admin recheck flow. After deploy, `POST /api/races/recheck` sweeps the
existing Firestore race docs plus known GCS draft/published race IDs one bounded page at a time (default 50; pass the
returned cursor to continue), hydrates catalog metadata from storage, and creates missing `races/{race_id}` documents
when a race already exists in GCS. The MCP `recheck_all_races` tool follows the cursor pages.

The 2026 research program is manifest-first rather than catalog-first. The
committed `shared/data/research_manifest_2026.json` defines the expected 506
contests and their official primary/runoff schedule. Firestore
`research_checkpoints/{race_id}` stores operator-attributed result evidence,
including two checks at least six hours apart before a result can be marked
stable. `/api/research/status` joins those sources to the race catalog and
deduplicated pipeline run/metric records. Published and draft artifact health
remain separate fields; the response never presents an unlabeled blend as
canonical.

The manifest is the default write allowlist. Queue, direct-run, and publish
writes require either manifest membership or an active coverage override with
an official source, reason, and approver. Known exclusions always return the
specific audited reason. Read, delete, cancel, and reconciliation routes are not
subject to admission, so the guard cannot strand an existing record.

Research on sitting officials has its own admin routes, described in
[pipeline-operations.md](pipeline-operations.md#research-on-sitting-officials):
`GET /api/officials/budget`, `POST /api/officials/queue`,
`GET /api/officials/drafts[/{slug}]` and
`POST /api/officials/{slug}/publish|unpublish`.

## Published-data API Surface

| Method | Path                       | Purpose                                                   |
| ------ | -------------------------- | --------------------------------------------------------- |
| GET    | `/races`                   | List published race IDs from `races/summaries.json`       |
| GET    | `/races/summaries`         | List published race summaries from `races/summaries.json` |
| GET    | `/races/chamber_forecasts` | Get published chamber forecast narratives                 |
| GET    | `/races/{race_id}`         | Get full published race data                              |
| POST   | `/payments/checkout`       | Create an allowlisted Stripe-hosted support checkout      |
| GET    | `/payments/session/{id}`   | Verify a returned Checkout session with Stripe            |
| POST   | `/payments/webhook`        | Receive signature-verified Stripe lifecycle events        |
| GET    | `/health`                  | Liveness                                                  |
| GET    | `/health/ready`            | Readiness                                                 |
| POST   | `/geocode/census`          | Census geocoder proxy: address -> state, congressional and state legislative districts, county, city and school districts (rate limited, address not logged) |

The production Cloudflare workflow copies the current published files from GCS into `web/static/` before building.
Public SvelteKit pages therefore load the bundled `/{race_id}.json`, `/summaries.json`, and
`/chamber_forecasts.json` assets from Cloudflare Pages. `VITE_PUBLIC_DATA_URL` remains an optional mode for a future
dedicated public bucket or another public static origin; it is deliberately unset while drafts and published data
share one private bucket. The FastAPI published-data routes are authenticated
fallback and operational interfaces; they are not the browser's public static
data path.

Public page traffic is therefore measured with the Cloudflare Web Analytics browser beacon, not inferred from
`races-api` reads. The authenticated `/analytics/traffic` endpoint queries Cloudflare's GraphQL API and caches the
result for the admin dashboard. API request analytics remain separate and describe `races-api` health only.

## Public Web Surface

The public SvelteKit site separates product introduction from race discovery:

- `/` is the editorial homepage. It demonstrates the research experience with a compact candidate comparison showing one issue at a time and a direct handoff to the complete comparison. An issue selector lets visitors browse available positions on desktop and mobile; the desktop preview offers issues backed by sources. The page shows selected national-election content and editorial standards, and links into the ballot lookup and directory; it does not collect an address.
- `/my-ballot/` is the focused address lookup and in-page national-election result flow. It is prerendered, indexable, and included in the sitemap as a useful public election-discovery page.
- `/elections/` is the browse and filtering surface for published election research. Search and office filters precede the state map; on small screens the map is optional and initially collapsed. Results are ordered by canonical state and title. Current launch coverage includes supported U.S. House, U.S. Senate, presidential, and gubernatorial races.
- `/races/{slug}/` and its candidate and comparison subroutes remain the detailed research surfaces. Race overviews surface the complete comparison near the race title and collapse long introductory copy on small screens. Candidate profiles use section and issue selectors on small screens, while desktop comparisons expose table relationships to assistive technology.
- `/officials/` lists sitting federal elected officials and governors, and `/officials/{slug}/` is one prerendered page per official. Both are built from the committed `web/src/lib/officials/officials.json`, not from GCS; header search, the sitemap, and the "Current office" link on candidate pages read the same file at build time.
- `/about/` publishes the project's identity and research methodology; `/methodology/` redirects to that section. `/corrections/`, `/privacy/`, `/terms/`, and `/funding-and-editorial-independence/` publish the correction, privacy, legal, and editorial-independence statements.

Public race names are deterministic for the supported U.S. Senate, U.S. House, and governor families. Pipeline outputs
persist canonical titles via `shared/race_titles.py`; the web formatter in `web/src/lib/utils/raceTitle.ts` also
normalizes legacy published records at render time. Race H1s, cards, search results, forecast surfaces, social metadata,
and browser titles must use that formatter instead of displaying the model-supplied `title` field directly. URLs and
canonical links continue to use the stable race ID and do not change when title copy changes.
- `/support/` offers one-time and monthly support through Stripe-hosted Checkout when the server-side Stripe secrets are configured. `/partners/` remains an informational contact page and does not create financial commitments.

The `/my-ballot/` route provides a no-server-storage election lookup. When `VITE_GOOGLE_MAPS_API_KEY` is configured, a visitor can select a U.S. address suggestion supplied directly by Google Places; the optional integration uses debounced requests and one autocomplete session token per search. The completed address is sent from the browser in a JSON POST body to the races-api `POST /geocode/census` proxy, which forwards it to the U.S. Census Geocoder and returns only the names and codes of the state, congressional and state legislative districts, county, city and school districts (never coordinates or census blocks); the address is not logged or stored, and never appears in a URL. Without Google configuration or if suggestions fail, visitors can enter the full address normally. The returned state and congressional district plus matched race IDs are retained in tab-scoped `sessionStorage` so results survive a refresh. The non-sensitive state and congressional district are also written as `state` and `district` URL parameters so a result can be bookmarked or shared without exposing the address; the current published catalog is matched again when that URL opens. Both the saved result and URL parameters are cleared when the visitor searches another address. Results transition in place on the focused route rather than returning to the homepage. The lookup is not a complete ballot and does not identify other state, local, judicial, or ballot-measure contests, so results link to VOTE411's personalized ballot guide for broader ballot information. The officials finder (`/officials/`) uses the same lookup; for a state with local data its result link also carries the county, city, school district and legislative districts (`county`, `city`, `school`, `senate`, `house`), and My Ballot ignores those fields. There is no durable address persistence. Correction reports use public GitHub issues; other public inquiries currently use mail links rather than a server-side CRM or form-processing service.

Support checkout sends only an amount and one-time/monthly mode to `races-api`; card and billing details go directly to Stripe Checkout and never enter Smarter.Vote's frontend or API. The API derives success and cancellation routes from an exact allowlist of public/local origins, applies checkout rate limits, and keeps Stripe credentials server-side in Secret Manager. The return page verifies the opaque Checkout session ID with Stripe before displaying a confirmed state; the signed webhook endpoint handles lifecycle notifications separately. If Stripe secrets are absent, checkout fails closed with a service-unavailable response.

Checkout throttling uses transactional Firestore counters keyed by the remote
client address. It is shared across Cloud Run instances and does not trust an
attacker-controlled `Origin` header. Counter documents expire through the
Firestore `rate_limits.expires_at` TTL policy.

## Agent Phases

```text
DISCOVERY -> IMAGES -> ISSUES -> FINANCE -> REFINEMENT -> POLLING -> FORECAST -> VOTER_RESOURCES -> REVIEW -> ITERATION
```

Update/rerun mode adds roster and metadata synchronization before re-researching an existing race.

## Storage

| Storage                               | Production Use                                                               |
| ------------------------------------- | ---------------------------------------------------------------------------- |
| GCS `drafts/`                         | Agent output awaiting admin review                                           |
| GCS `races/`                          | Authoritative published race JSON and central `summaries.json` build input  |
| GCS `retired/`                        | Archived previous versions                                                   |
| GCS `official_drafts/`, `officials/`  | Drafts and published research on sitting officials                           |
| Firestore `official_spend`            | Spend ledger and total cap for officials research                            |
| Firestore `pipeline_queue`            | Durable work routing, leases, dispatch state, and terminal status            |
| Firestore `pipeline_runs`             | Run status, progress, and logs                                               |
| Firestore `rate_limits`               | Shared transactional API throttling counters with TTL cleanup                |
| Firestore `races`                     | Race catalog metadata for admin listing/filtering, plus status and history   |
| Secret Manager                        | API keys and admin secrets                                                   |

GCS `checkpoints/` (continuation handoff) and `artifacts/` (run artifacts) are
also worker-written. The `pipeline-job-<env>` service account can read the whole
data bucket but can write only `drafts/`, `official_drafts/`, `retired/`,
`checkpoints/`, and `artifacts/` (an IAM-conditioned `roles/storage.objectAdmin`,
`infra/pipeline-job.tf`). Publishing to `races/` and maintaining
`races/summaries.json` is done only by races-api. The local Docker worker uses
the workstation's ADC and is not bound by this.

### Scheduler authentication

Every admin route uses `verify_token` (Auth0 JWT or `X-Admin-Key`). The single
exception is read-only `GET /api/queue`, which uses `verify_token_or_scheduler`
(`services/races-api/auth.py`): it additionally accepts a Google-signed OIDC ID
token from the queue-backlog Cloud Scheduler job, verified with
`google.oauth2.id_token.verify_oauth2_token` against `SCHEDULER_OIDC_AUDIENCE`,
with `email` equal to `SCHEDULER_INVOKER_EMAIL` and `email_verified` true. Both
env vars are set by Terraform; when either is empty the OIDC path is off.

## Local Development

`pipeline_client/backend/main.py` is local-only and exposes runner/debug routes. The permanent Docker worker is started with `WORKER_GIT_COMMIT=$(git rev-parse HEAD) docker compose -f docker-compose.worker.yml up -d --build` and claims only `runner=local` items, which is the production default; it is not deployed by Terraform and must be rebuilt by hand after pipeline fixes merge (see `CLAUDE.md`). Production correctness should be tested against `services/races-api` plus the shared queue processor.

## Migration Guardrails

- Treat `services/races-api` as the canonical API contract.
- Treat `pipeline_runs` as the only run-history store. Do not recreate
  `races/{race_id}/runs` subcollections.
- Do not add new production-only behavior to `pipeline_client/backend/main.py`.
- Keep `web/src/lib/services/pipelineApiService.ts` aligned with `services/races-api` responses.
- Keep queue option models in sync with `pipeline_client.backend.models.RunOptions`.
- Targeted update runs default to `baseline_source="latest"`, loading a draft before falling back to published data. Use
  `baseline_source="published"` when repairing the public version and an existing draft must be ignored. Continuation
  checkpoint payloads still take precedence, and `force_fresh=true` still disables all baseline loading.
- Prefer shared helpers for validation and summary shaping instead of duplicating logic.
