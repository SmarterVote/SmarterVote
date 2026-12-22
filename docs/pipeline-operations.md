# Pipeline Operations Runbook

This is the canonical operator guide for running, monitoring, reviewing, costing,
and publishing SmarterVote race research. Architecture details live in
`docs/architecture.md`; deployment mechanics live in `docs/deployment-guide.md`.

## Non-Negotiable Rules

- Runs write drafts. They do not publish automatically.
- Review the complete draft and every warning/error before publishing.
- A passing numeric grade is not sufficient by itself. Publication rejects any
  unresolved warning-or-higher review flag, including deterministic link and
  profile-quality flags.
- Use the deployed `races-api` and GCS data as operational truth. Local files are
  fixtures unless a local-only direct run was explicitly requested.
- Preserve unrelated worktree changes. Do not reset a dirty tree to deploy.
- Record model/search cost and cloud compute separately, then report the combined
  total without double counting.

## Execution Paths

### Local Docker worker against the cloud queue

This is the preferred workstation path. It uses the same Firestore queue,
`AgentHandler`, storage, run records, and logs as Cloud Run, but claims only
items queued with `runner=local`.

```powershell
WORKER_GIT_COMMIT=$(git rev-parse HEAD) docker compose -f docker-compose.worker.yml up -d --build
docker compose -f docker-compose.worker.yml ps
docker compose -f docker-compose.worker.yml logs -f pipeline-worker
```

The worker reads credentials and configuration from the compose environment.
Confirm `ADMIN_API_KEY`, OpenRouter/search keys, GCP project/storage settings,
and application-default GCP credentials before assuming a pending item is stuck.

Build with `WORKER_GIT_COMMIT=$(git rev-parse HEAD)` set so the image is stamped
with its source commit. The worker logs that commit at startup and warns when it
cannot report one — an unstamped image is treated as suspect rather than current,
because a container built before a merged fix keeps claiming work and writes bad
data with no error. Check the startup line before trusting a "did the fix work"
test, and remove stale containers rather than leaving them stopped: a `docker
start` on one silently returns old code to the queue.

### Cloud Run Job

The production-shaped path is:

```text
races-api queue request
  -> Firestore pipeline_queue
  -> pipeline-job-{environment}, with QUEUE_ITEM_ID override
  -> pipeline_client.worker
  -> shared queue processor and AgentHandler
  -> Firestore pipeline_runs and logs
  -> GCS drafts/{race_id}.json
```

Queue with `runner=cloud_run`. The races API service account needs permission to
execute the job with overrides. The job and API must use matching, tested source
revisions. A successful dispatch is not a successful run; monitor the run record
to terminal status.

### Direct local run

Runs the agent in-process, without the queue. It makes paid calls. Use only for debugging:

```powershell
python -m pipeline_client.agent <race_id>
```

## Choosing a Run

The ordered steps are:

```text
discovery -> images -> issues -> finance -> refinement -> polling
  -> forecast -> voter_resources -> review -> iteration
  -> results (only when named in enabled_steps)
```

Fetch the current step list from `/steps` or the `list_pipeline_steps` MCP tool
instead of hard-coding UI labels or weights.

### Fresh run

Use a fresh run for a new/bad race whose roster and full profile cannot be
trusted:

- `force_fresh=true`
- full ordered steps
- `baseline_source` is irrelevant when no baseline is used
- bound candidate count only when intentionally testing

Fresh runs should establish the roster from authoritative election sources
before researching candidates. Election returns and primary results are roster
evidence, never polling.

### Update run

Use an update when the existing race is generally good:

- default `baseline_source=latest` loads the draft first, then published data
- use `baseline_source=published` when an existing draft must be ignored
- when `enabled_steps` is omitted, the worker defaults to `discovery`,
  `images`, `finance`, `refinement`, `polling`, `forecast`, and
  `voter_resources`
- ordinary updates skip `issues`, `review`, and `iteration`; opt into them only
  when the correction goal justifies their cost
- explicit `enabled_steps` always override the update default
- pass `candidate_names` for candidate-specific repair
- use `review` after material issue or narrative changes and `iteration` only
  when model-assisted correction is appropriate

Update evidence is monotonic: ordinary updates merge source lists and preserve
existing citations. An obsolete URL must be removed explicitly. Confirmed HTTP
404/410 candidate sources are removed deterministically and tombstoned so
baseline restoration cannot reintroduce them.

### Default versus premium models

There are two model profiles, `default` and `premium`, plus `custom` for a run
that sets roles by hand. (A third, `balanced`, was removed: it was strictly
dominated by `default` — a weaker primary model at a higher input price.)

`cheap_mode=true` is the default for routine and targeted work. It selects the
`default` profile but does not bypass review or quality gates. Set
`cheap_mode=false` only when intentionally paying for `premium`. Model overrides
should be exceptional and recorded in the run note. Runs queued under the
retired profile names still resolve: `economy` and `balanced` map to `default`,
`quality` maps to `premium`.

The largest update cost drivers are issue research across every
candidate/issue pair and repeated whole-profile review. A narrow research step
can still be expensive when the complete review packet is sent to three
reviewers before and after iteration. Prefer one well-specified targeted run
over a sequence of speculative reruns.

### Post-primary decision rule

Verify the general-election roster against official candidate lists or official
primary results before queueing:

- use fresh research when the profile mixes offices, retains primary losers,
  treats running mates as candidates, or otherwise has an untrustworthy roster
- pass a verified `candidate_names` list to constrain the repair
- use an update when the roster and issue record are usable but finance,
  polling, forecast, images, voter resources, or current metadata are aging
- election returns are roster evidence, never opinion polling
- keep both outputs as drafts until the roster and refreshed fields are
  reviewed

The admin Batch Queue dialog opens on the low-cost update preset. **All on**
restores the complete step set, **Update default** restores the maintenance
preset, and **Discovery only** isolates roster/metadata work. `force_fresh`
changes baseline loading but does not silently change an explicit step list.

## Queueing Through MCP

Common tools:

- `get_research_manifest`: complete expected 2026 coverage and official event
  schedule; a sourced override admits a newly scheduled contest without waiting
  for a code deployment
- `get_research_program_status`: all 506 expected races with separate
  published/draft provenance, result/discovery/issue states, orphaned catalog
  records, and actual spend grouped by workflow
- `get_research_result_checkpoint`, `record_research_result_checkpoint`:
  read or record operator-attributed official result evidence without queuing
  pipeline work; `stable` requires two checks at least six hours apart
- `scan_catalog`: compact prioritized inventory with research tiers, coverage,
  traffic, freshness, and persisted asset-audit findings
- `plan_repairs`: non-mutating, independently queueable race/candidate repair
  groups with calibrated-or-static cost and search ceilings
- `audit_issue_research_readiness`: compact read-only issue/roster workstreams
  for selected races or the entire catalog; batches repair-plan reads and can
  return summary-only output or a rating/demand-ordered issue queue and
  five-race competitive refresh groups for routine planning
- `audit_race_assets`: bounded source/photo URL and image-quality checks;
  `persist=true` stores the evidence on the catalog record
- `refresh_race_core`: canonical low-cost roster/summary, image, polling,
  forecast, and voter-resource refresh. Discovery must establish exact-contest
  roster evidence before downstream work; debug evidence is enabled by default.
  With an evidence-backed baseline, roster and metadata agents may each perform
  one current search and explicitly exit when nothing material changed. Use
  `force_fresh=true` to bypass this maintenance fast path.
- `queue_races`: one or more races with full options; `enabled_steps` is
  required and a call is capped at 10 races unless `confirm_large_batch=true`
- `run_race`: one race; `enabled_steps` is required
- `unpublish_race`, `delete_race`, `delete_draft`, `restore_race_version`:
  destructive; each requires `confirm=true`
- `list_active_runs`, `get_queue`: queue/worker state
- `get_run`, `get_run_logs`: status and cursor-based logs
- `get_race_data(draft=true)`: inspect output
- `publish_race`, `publish_races`: publish only after approval
- `get_run_diagnostics`, `summarize_run_costs`: run health and exact cost
- `get_pipeline_metrics`, `get_pipeline_metrics_summary`: cost reporting

The admin console's **2026 Research** tab is the operator view of the same
canonical status. It includes manifest-only races, primary/runoff timing,
checkpoint state, discovery and issue readiness, 30-day Cloudflare page demand,
and per-race workflow spend. Use demand to order September issue work, but do
not infer result stability from traffic or from an artifact's
`contest_stage`; record the official checkpoint first.

Known invalid races are blocked from queue, direct run, and publish. Unknown
special or newly scheduled elections require an active coverage override with
an official source URL, reason, and approver. Reads, deletion, cancellation,
and reconciliation remain available even when a race is outside the manifest.

Race deletion archives every active published and draft artifact into retired
version storage before removing active blobs and the catalog record. If any
required archive copy fails, deletion fails before removing data. Retired
versions remain available through the version list/read/restore APIs.

Local-worker cancellation snapshots the live token, provider-cost, search, and
phase accumulators before clearing the run, so `summarize_run_costs` reports
actual partial spend instead of an unevidenced zero for future cancelled runs.

Queue each `repair_groups` item independently. The combined
`recommended_steps` and `candidate_names` fields are summaries, not a safe
queue payload when candidates need different work. Estimates use a 25% margin
over compatible observed per-phase spend, with the static missing-work estimate
as a floor.

Catalog health records strong contest-matched roster evidence, terminal and
sourced issue coverage, field-level freshness, finance/voting coverage,
forecast evidence lineage, and pipeline/validation health. Use
`audit_race_assets(..., persist=true)` when URL reachability, content type, or
thumbnail quality matters; presence alone is not treated as verification.

Roster editing tools accept both normalized evidence fields and the native
`web_search`/model result aliases (`evidence_text`, `text`, `context`, or `snippet`, plus
`retrieved` and `date`). The handler preserves those
as durable evidence, infers only recognizable source classes, and still applies
current-cycle and exact-contest checks. In production agent loops, the handler
also cross-checks each cited URL against the loop's actual search/fetch trace;
model-supplied retrieval metadata cannot promote a URL the run never observed,
and completeness evidence must have been fetched as page content. A refresh may
reuse an exact URL's already-persisted tier-1/2 content evidence; it reuses the
stored source object, never the model's new claims about an unfetched page. A
trusted persisted source is considered automatically during finalization, so a
low-cost refresh does not depend on the synthesis model repeating its URL.
Deterministic cleanup runs immediately before review and again after any review
iteration. It drops null or blank candidate social-link values before schema
validation, preventing legacy optional fields from turning
an otherwise valid review into a schema error.
The candidate source-removal tool is atomic when an issue citation is involved:
it refuses to remove the last source from a substantive stance. Add replacement
evidence first, or rewrite the stance as the documented-absence marker, so a
cleanup pass cannot leave a sourced research audit attached to `sources: []`.
Accepted removals are retained in `pipeline_state.removed_source_urls` across
schema normalization so a later baseline-preservation pass does not restore the
deleted URL.
For a pre-primary special contest, completeness matching uses the primary date
stated in `primary_status`, not a later general-election date stored on the
profile. After the primary, a special-general roster instead matches the active
general-election date in `race_identity.election_date`. A
blocked/error tool result and its bounded reason are recorded in debug logs and
surfaced to the model as a failure. After two consecutive blocked edits, roster sync
keeps the accumulated research but escalates subsequent synthesis to the
stronger roster fallback and directs it to obtain higher-priority evidence
instead of repeating the same invalid payload.
Roster sync receives the run goal and cannot end successfully until it calls
`finalize_roster`; that gate requires a locked contest identity plus qualifying
current-cycle exact-contest evidence for every active candidate. It separately
requires retrieved completeness evidence quoting a qualified, certified, or
official-ballot list that names every active candidate; candidate-by-candidate
proof alone cannot establish that nobody was omitted. Special-election evidence
must identify the special contest and its verified date. Successful finalization
atomically applies the submitted complete roster (preserving matching candidate
profiles), so a final synthesis turn can add or remove the whole field without
one tool turn per name. It persists the audit under
`pipeline_state.roster_research`. If the gate does not
pass, update mode persists `roster_finalization_pending` across any continuation.
The roster verifier may first remove candidates with qualifying exit evidence
and then gets one recovery attempt through the same strict `finalize_roster`
contract. A successful recovery clears the pending marker. If recovery still
cannot prove the whole field, the run records an explicit provisional-roster
health reason and continues any requested downstream maintenance; it never
turns candidate-by-candidate evidence into completeness by weakening the gate.

Update discovery applies race metadata with the same end-of-phase discipline.
Its last turn is reserved for a stronger synthesis model and forced to call
`finalize_metadata` with the complete active roster, a substantive race
description, and a sourced 2-3 sentence biography for every candidate. The
handler verifies that every cited URL appeared in the run's actual search/fetch
trace and applies the payload atomically, then records the audit under
`pipeline_state.metadata_research`. This prevents useful research from being
lost merely because the exploratory turns reached their limit. Missing or thin
summaries are filled even when their biographical facts predate the prior run.

Polling matchups are evaluated against their contest stage. A primary poll may
legitimately include only candidates from one party, so `remove_poll` rejects
attempts whose sole rationale is that the poll omits the other party or does not
contain the full race roster. Reports of the same sample/topline under a sponsor
and pollster name within three days collapse to one poll, and adding a real poll
clears any stale `No public polling found` note. An explicit `roster mismatch`
rationale is also blocked, preventing a candidate-filtered turn from mistaking
its narrow view for the complete race. Enabled steps also clear their own prior failure
and remaining-work markers before rerunning; failures from unrelated steps are
preserved and any failure that recurs is recorded anew.

Roster authority order is: official election authority/certified ballot or
result; official party qualification list when the party administers primary
qualification; FEC corroboration for federal candidates; then a current
exact-race Ballotpedia page and reputable news/campaign sources. The
`ballotpedia_election_lookup` extraction is advisory only because a page can
contain stale-cycle, primary, or unrelated navigation tables. Its names must
never drive an add/removal alone or override a current official source. A
successful lookup does record its exact parsed page as fetched provenance, so
the normal source-class, exact-contest, current-cycle, and independent roster
adjudication gates can evaluate a Ballotpedia completeness citation without a
second fetch of the same bot-protected page.
Completeness is judged per source first. If every ordinary judgment rejects,
the pipeline sends the combined, bounded evidence packet to one stronger
independent Claude Opus reviewer. Approval still passes through the same deterministic
source-class, retrieved-content, exact-contest, and current-cycle gates; a
negative, unavailable, or unparseable second review remains fail-closed. This
fallback applies only to whole-roster completeness, never candidate membership
or removal.
If the stronger reviewer emits no parseable JSON, it gets one bounded
JSON-only retry; a second malformed or unavailable response remains fail-closed.
The lookup has a short, best-effort timeout: when ample invocation time remains,
a timeout is logged and model-backed roster research continues. It triggers a
durable handoff only when the invocation is genuinely near its checkpoint
deadline. Update runs mutate the handler's checkpoint object directly so a
handoff cannot persist stale completed-unit markers from the baseline.

Removals have three paths, chosen by what the evidence actually supports:

- **Exited the race** — a reason describing the withdrawal, disqualification, or
  dated primary loss. A cited current-cycle source naming the candidate satisfies
  this on its own; the reason text does not also have to match a keyword.
- **`wrong_contest=true`** — evidence placing the candidate in another
  office/district. The handler checks the citation is a real, current-cycle
  source naming the candidate; whether the page describes a different office is
  the model's reading, not a keyword match, so this works for every race type.
- **`not_on_roster=true`** — nothing supports the candidacy and the best roster
  listing for this exact race omits them. The listing must name at least two
  other candidates on the profile (proving it loaded and enumerates the field)
  and cannot affirmatively list the candidate being removed. Evidence may name
  that person only when it explicitly describes the omission, withdrawal, or
  disqualification. It cannot remove the incumbent.

Absence is only evidence when it comes from a source that demonstrably has the
roster. A page that failed to load, returned nothing, or was truncated is not
proof of absence, which is why the two-corroborating-names rule exists.

Page fetches that hit bot protection retry through the Jina Reader text proxy.
Set `JINA_API_KEY` for the authenticated quota — the anonymous quota is shared
and low, and once spent it answers 403 for every host, which silently strands all
roster evidence at snippet (tier 3). A run whose proxy fetches all fail logs a
single explicit outage warning rather than one indistinguishable error per URL.

Budget ceilings bind per unit of work — one candidate/issue pair, one roster
sync, one review pass — not per phase. A phase-wide allowance is shared by every
unit in a fan-out, so a large roster exhausted it partway and whichever candidate
was researched last recorded empty verdicts that then failed review as
undocumented absences. Run-wide search/token ceilings remain as runaway guards.
Runs also cap uncached page fetches and fetched characters, and persist per-phase
token/provider/search/page attribution across continuation handoffs. Cost
attribution still rolls up by phase family; only budgeting is per unit. Defaults
are documented in `.env.example`.

For an issue unit, a ceiling ends further searching but does not manufacture a
result. The last turn escalates to a stronger model when the catalog defines
one for the model in play (`shared.model_catalog.MODEL_ESCALATION`), receives the accumulated evidence, and is forced to call
`set_issue_stance`. A documented absence is always stored as the exact marker
`No public position found` with low confidence, including when a later review
model tries to append its research explanation to the stance field. The
per-issue research audit records whether the required search actually occurred.
The terminal result must be either a sourced factual stance or that exact
marker. The latter is accepted only when the
durable `pipeline_state.issue_research` audit records at least two search/fetch
actions. Retry exhaustion leaves the unit incomplete and visible to review;
it is never converted into a no-position finding.

Example core refresh:

```json
{
  "race_ids": ["pa-house-10-2026"],
  "baseline_source": "latest",
  "cheap_mode": true,
  "debug_mode": true,
  "goal": "Verify the exact-contest roster and refresh summaries, polling, and forecast."
}
```

The all-catalog recheck is cursor-paged because a full storage hydration can
outlive the Cloud Run request deadline. MCP `recheck_all_races` follows all
bounded pages automatically; direct API callers must continue with
`next_cursor` while `has_more` is true.

Example targeted update:

```json
{
  "race_ids": ["ca-house-03-2026"],
  "runner": "local",
  "cheap_mode": true,
  "baseline_source": "latest",
  "candidate_names": ["Candidate One", "Candidate Two"],
  "enabled_steps": [
    "discovery",
    "images",
    "finance",
    "refinement",
    "polling",
    "forecast",
    "voter_resources"
  ],
  "goal": "Refresh time-sensitive non-issue fields while preserving the verified roster and issue evidence.",
  "note": "Low-cost post-primary maintenance update",
  "save_artifact": true
}
```

Example fresh cloud run:

```json
{
  "race_ids": ["state-house-00-2026"],
  "runner": "cloud_run",
  "cheap_mode": true,
  "force_fresh": true,
  "enabled_steps": [
    "discovery",
    "images",
    "issues",
    "finance",
    "refinement",
    "polling",
    "forecast",
    "voter_resources",
    "review",
    "iteration"
  ],
  "goal": "Build and validate a complete current profile.",
  "save_artifact": true
}
```

Use `debug_mode` for a small diagnostic run when investigating cost, retries,
handoffs, or context behavior. Debug mode increases observability, not quality,
and does not reduce cost.

When `save_artifact` is enabled, both direct and queued worker runs persist a
sanitized run artifact and attach its ID to the terminal run and queue records.
The artifact omits the duplicated in-memory agent log list; use the bounded
diagnostics export for the chronological log timeline. The supported local
worker compose file sets `STORAGE_MODE=gcp`, so these artifacts survive a
container rebuild in the configured GCS bucket rather than its ephemeral
filesystem.

## Monitoring

Track the returned `run_id`, not only the queue item ID.

1. Confirm the item moves from `pending` to `running`.
2. Inspect `current_step`, overall progress, step progress, and
   `progress_updated_at`.
3. Fetch logs with the opaque `next_cursor`; do not repeatedly download the
   entire log history.
4. Treat a long research/tool call as active when logs and progress timestamps
   continue moving.
5. On terminal status, inspect `completed_at`, error data, draft output, and
   `agent_metrics`.

Do not leave required command sessions or runs unobserved. A queue dispatch can
fail before job start; a worker can lose its lease; a job can complete without a
publishable draft.

Run and queue reads never repair stored state. If an admin view reveals stale
or superseded active records, call `POST /runs/reconcile` and
`POST /api/queue/reconcile`; both mutations are explicit and auditable. New
writers maintain `activity_at`, which is the canonical timestamp for active-run
queries and sorting.

For diagnostics, download
`GET /runs/{run_id}/diagnostics` or use **Export diagnostics** in the admin UI.
The sanitized `smartervote.pipeline-diagnostics.v1` bundle includes run, queue,
logs, timeline, catalog data, draft, and computed quality summary. It excludes
raw prompts, model responses, fetched page bodies, and secrets.

## Detailed Quality Review

Review the draft, not only run logs.

### Race and roster

- office, district, election date, and contest stage are correct
- candidate roster matches authoritative current-cycle sources
- incumbent status means the exact office being contested
- withdrawn, defeated, or prior-cycle candidates are absent

### Candidates and evidence

- every candidate has a supported summary
- all 12 canonical issues exist
- every substantive stance has at least one reliable source
- a documented absence uses the canonical no-public-position wording
- finance and voting/public-record narratives have their own sources
- source URLs belong to the correct candidate
- update source counts have not regressed unexpectedly

### Polling and forecast

- pollster is real and named, never `Example`, `Unknown`, or a placeholder
- election/primary results are not stored as polls
- matchup names match the roster exactly
- forecast poll count agrees with accepted polling
- years served are not confused with completed terms
- forecast rationale, winner, probabilities, margin, rating, and cited inputs
  are internally consistent

### Reviews

- all model reviewer verdicts and flags are examined
- automated link validator has no warning/error
- automated profile-quality validator has no warning/error
- `validation_grade.passed` is true
- grade is recomputed after deterministic validators

If any warning/error remains, do not publish. Repair the cause and rerun the
smallest sufficient steps.

## Publication

Publishing copies the approved draft into the published GCS race path, updates
the summaries index/catalog, and removes or supersedes draft state according to
the API implementation.

Before publish:

1. Fetch the final draft again.
2. Confirm candidate/source counts, forecast semantics, polling, reviews, and
   grade.
3. Confirm the run being reviewed is the latest run for that draft.
4. Record its costs.
5. Publish through `races-api`/MCP, never by manually copying JSON.

After publish:

1. Fetch with `draft=false`.
2. Confirm the published payload matches the approved draft.
3. Confirm the race is absent from unpublished-draft listings.
4. Verify the public/static-data path after the web deployment when applicable.

### Stable results and publish gates

- Treat a roster as settled only when an official exact-contest source shows every
  advancing candidate, no open count or runoff can change the field, and two checks
  at least six hours apart match. Record the checkpoint; a changed fingerprint or
  degraded run goes to manual review, never an automatic retry.
- Reject name-collision, shared-file, product, group, historical, or otherwise
  unverified candidate images. A null image is better than a wrong face.
- Publish only through the readiness gate and with explicit authorization. Reviewed
  issue runs also need `validation_grade.passed`, no literal placeholder text, and
  populated finance/voting fields where applicable.

### Chamber forecasts

Generate chamber forecasts after the race forecasts are published, or the chamber call
is built from stale probabilities. Generate, review the draft, publish, then run
`verify_live_forecast_page_data`. Rerun a race forecast only when it is missing, stale,
or inconsistent.

## Research on Sitting Officials

Research on one official (`shared/official_research.py`) is separate from race
research. It costs money only with `--execute` and a cap. Without them the
command prints who, which steps, which models and an estimate:

```bash
python -m pipeline_client.officials research --state AR --city Fayetteville --us-house-district 3
python -m pipeline_client.officials research --slug tom-cotton --execute --max-usd 0.75
python -m pipeline_client.officials review --draft tom-cotton --execute --max-usd 0.50
python -m pipeline_client.officials ledger                      # spent, held and left
```

**Who.** `--city` and `--county` select everyone who represents the place:
local and school officials, legislators and judges whose district covers it,
statewide officers, both senators and the governor. The data knows which
counties a district reaches, not whether it covers a given city. People it
cannot settle are listed as "May represent this place"; confirm them with
`--district ID`, or take them all with `--include-possible`. The U.S. House
district is always given by hand. Gaps in the data, such as a
school board with no members listed, are printed too. Officials are researched in priority order,
so a cap cuts the least useful ones.

**Steps.** `identity` (free) → `summary` → `actions` → `issues` → `review` →
`iteration`; `issues` needs `review`. Each office is asked only about issues it
has power over (`ISSUE_SCOPE`). Judges are never asked about issues. A page
counts as a source only if it names the person, the office and the place.
`review` alone scores an existing document, also one written by hand, and does
not change its research.

**Comparing models.** `--model-profile`, or `--model primary=ID` and
`--model small=ID`, change the research models. Reviewers and their prompt stay
the same, so scores compare. Keep runs apart with `--run-label NAME`
(`runs/NAME/drafts/`). `agent_metrics.steps` in each draft holds cost, tokens
and models per step.

**Caps.** Every model and search request first reserves the most it can cost
in a ledger, against three caps: the official, the batch (`--max-usd`) and the
total, which starts at $10. The price is the higher of OpenRouter's live list
and the catalog, plus 25%, and is sent as `provider.max_price`, so routing
cannot exceed it. The reservation is then replaced by the billed cost. After a
timeout or a crash it stays counted as spent. A cap needs room for the worst
case of the next call, about $0.30 for the dearest reviewer, so a run can stop
with that much unspent. `--execute` refuses to start
without the live list. Raise the total with `ledger --set-total-cap`.

The ledger is `data/officials/spend_ledger.json`, or Firestore
`official_spend/ledger` when `FIRESTORE_PROJECT` is set (`--ledger` picks one).
Each has its own total, so use one of them. It does not see race runs or other
use of the same key: also set a credit limit on the key in OpenRouter.

**When a cap stops a run,** a checkpoint is kept. Repeat the command to
continue; a new batch gets a new cap, `--batch ID` keeps the old one. Without
`--fresh`, finished work is reused and only gaps are researched. Checkpoints in
GCS are deleted after 7 days.

**Reusing race research.** `--races DIR` takes a folder of published race JSON
and adopts stances on the same person whose sources pass the identity check.
`--skip-reusable` leaves those people out.

**In production,** `queue_officials` (MCP) or `POST /api/officials/queue`
estimates by default and queues at most 10 officials per call. Only the local
Docker worker runs these items; rebuild it first. Drafts go to
`official_drafts/`. `publish_official` copies a finished draft that passed
review, without internal fields, to `officials/`, and the site shows it after
its next deploy.

**Places without a structured source.** There is no LLM discovery. If it is
needed, add it as an adapter in `officials_discovery/` that returns the same
records, runs its model calls inside `SpendGuard.active()`, and keeps a person
only when `identity.check_page` accepts a cited page.

## Cost Accounting

Per-race spend thresholds:

| Work | Plan | Inspect above | Stop above |
| --- | ---: | ---: | ---: |
| Core refresh | $0.10 | $0.15 | $0.25, unless the escalation is understood |
| Reviewed issues | $0.72 | $0.75 | $1.25, unless explicitly overridden |

Count failed and cancelled spend, and classify the workflow from `enabled_steps`, not
`cheap_mode`.

The authoritative per-run model/search fields are under `agent_metrics`:

- `llm_cost_usd`: provider-reported model cost
- `search_cost_usd`: metered search cost
- `cost_usd`: combined provider model plus search cost
- `cost_source`: `provider` or `estimated`
- `estimated_usd`: catalog estimate for comparison/fallback
- prompt, completion, and total tokens
- `serper_calls`, model breakdown, duration, context, retry, and review metrics

Use `cost_usd` as the API total when present. Do not add `llm_cost_usd` and
`search_cost_usd` to it again. If `cost_usd` is absent, report the estimate and
label it estimated.

Cloud compute is separate. Obtain attributable Cloud Run/other GCP spend from
the billing export or `/pipeline/gcp-costs`; local worker compute is not a GCP
charge. Report:

```text
run API cost = agent_metrics.cost_usd
cloud infrastructure cost = attributable billed/estimated GCP compute
run all-in cost = API cost + cloud infrastructure cost
multi-run total = sum of each all-in cost
```

The metrics API reconciles `pipeline_metrics` with `pipeline_runs` by `run_id`
so recent runs are not hidden by a populated but stale cost collection. It
supports both top-level and payload-nested legacy `agent_metrics` layouts.

When comparing update versus fresh cost, include:

- enabled steps and candidate count
- total tokens and search calls
- number and models of review calls
- whether iteration caused a second full review packet
- runner and cloud compute
- failed/diagnostic attempts, reported separately from successful runs

Firestore cost is bounded independently of model/search cost:

- active log polling uses the opaque `next_cursor` and reads only newer logs
- routine progress writes are coalesced; step boundaries and terminal state
  still write immediately
- live and per-run log buffers are capped and long messages are truncated
- diagnostics exports read at most 2,000 log documents and report truncation
- retention defaults expire completed queue records, checkpoints, debug
  artifacts, and run logs instead of retaining them indefinitely

Do not poll from the beginning with numeric `since`, repeatedly stream full
collections, or enable debug capture for broad batches.

## Update-Run Cost Optimization

The low-cost step default removes the largest avoidable phases. For
`refresh_race_core`, an evidence-backed baseline up to 90 days old enables a
one-search no-change exit in roster and metadata work. The age threshold is
only probe eligibility—not a blind cache—and is configurable with
`PIPELINE_REFRESH_PROBE_MAX_BASELINE_DAYS` (1–365). The agent must search, cite
a returned URL, make no edits, and explicitly call the no-change tool. Accepted
exits are logged and stored in `pipeline_state.skipped_units`; uncertainty or a
detected change continues through normal research.

Remaining improvements should be implemented in this order:

1. Add deterministic staleness gates per field so a recent image, voter link,
   finance snapshot, or forecast can be skipped without an LLM call.
2. Use source-specific deterministic adapters for FEC/state finance and polling
   catalogs, then ask the model only to interpret changed records.
3. Build a compact baseline delta packet instead of repeatedly sending the
   whole profile to metadata/refinement agents.
4. Persist per-step fingerprints, source access times, and no-change outcomes
   so subsequent runs can make explainable skip decisions.
5. Run review only for changed sections and only when a publication-quality
   decision needs it; retain the deterministic quality gate for all drafts.

Measure each improvement with debug diagnostics: wall time, iterations, model
calls, prompt/completion tokens, search calls, Firestore writes/reads, changed
fields, and quality findings. A cheaper no-op update is successful only if it
preserves roster correctness and evidence.

## Deployment and Runtime Verification

Normal deployment is CI/Terraform; see `docs/deployment-guide.md`. For an
explicit development hotfix, build immutable worker/API tags from the same
source state, push both, update the Cloud Run job/service, and record the
revision. Do not deploy a dirty tree accidentally.

Required verification:

```powershell
pytest -q
WORKER_GIT_COMMIT=$(git rev-parse HEAD) docker compose -f docker-compose.worker.yml up -d --build
docker compose -f docker-compose.worker.yml ps
```

Smoke-test the API image before deployment:

```powershell
docker run --rm <races-api-image> python -c "import main; import gcs_helpers"
```

After deployment:

- Cloud Run service routes 100% traffic to the intended revision
- Cloud Run job points at the intended worker image digest
- `/health` and `/health/ready` pass
- metrics endpoints return current runs and costs
- one bounded run succeeds through the intended runner

### Council minutes

Web search does not find votes recorded in council minutes, so download them once
before researching a council. It costs nothing, and every member's research reads
the same file:

```bash
python -m officials_discovery.minutes ar/fayetteville --since 2021   # writes data/officials/minutes/
```

Members' split votes, amendments and sponsorships then go into the prompts with
the page to cite. Two members with one surname are told apart by the titles in
the attendance list; without titles, neither gets excerpts. To add a city that
uses Laserfiche WebLink, add it to `ARCHIVES` in `officials_discovery/minutes.py`
and check a few extracted votes by eye: the reader in
`pipeline_client/agent/officials/minutes.py` expects the wording Fayetteville's
clerk uses. Without a file, research runs as before.

## State and Local Officials (discovery)

`officials_discovery/` lists the people in state, county, city and school offices.
It reads public pages over plain HTTP: no LLM, no paid search, no keys, no cost.
Federal officials and governors stay in `scripts/generate_officials.py`.

```bash
python -m officials_discovery ar            # read every source, write web/src/lib/officials/states/ar.json
python -m officials_discovery ar --check    # validate the committed file, offline
python -m officials_discovery ar --report   # seats expected, found and vacant per office
```

Needs `npm ci` in `web/` (the file is formatted with prettier). A run takes about
30 minutes because one site asks for 20 seconds between requests. While
developing, pass `--cache DIR` with a directory outside the repository.

Before committing, read what the run prints:

- **Disagreements**: the first source listed in the state module wins. When it is
  the outdated one, add an entry with its source to `states/ar/resolutions.py`.
- **Problems** make the command exit 1. A source that cannot be read keeps its
  people from the committed file, with a note in their coverage rows. A page
  read by hand that no longer names someone drops that person.
- **Not written**: an office lost more than 10% of its people. Check why, then
  pass `--allow-drop`.

Refresh Arkansas soon after each January 1 and after the legislature convenes.
Most county terms end on that day, and the file lists only people in office on
its `as_of` date. At that point:

1. Move `TERM_END` in `states/ar/__init__.py` and `SESSION` in
   `states/ar/legislature.py` to the new term.
2. Add the latest certified election to `ELECTIONS` in `states/ar/elections.py`.
3. Read the pages in `states/ar/washington.py` again. Several of those sites
   refuse programs, so nothing else will notice a change there.

Contacts pass through `privacy.py`: only office mailboxes, telephones and public
buildings are kept. Do not bypass it, and do not add a source whose robots.txt or
terms forbid automated reading.

To add a state, create `officials_discovery/states/<code>/` with a `STATE` that
declares its offices, its sources in order of authority, and its known gaps. Each
source is one module whose `load(context)` returns a `Roster`. `adapters/` has
ones that work for any state (Open States, Tally election results, hand-read
pages). The framework itself should not need a change.

## Failure Recovery

### Pending local item

- verify the local worker container is running
- verify it was rebuilt from current source
- confirm the item has `runner=local`
- inspect worker logs and GCP credentials

### Cloud dispatch failure

- inspect queue `dispatch_status` and operation/error fields
- verify job name, region, image, and service-account permission to execute with
  overrides
- do not mark the run failed solely from an HTTP client timeout if a Cloud Run
  operation was created

### Stalled or expired run

- check lease and progress timestamps
- inspect cursor-based logs and Cloud Run execution state
- let the queue processor reclaim an expired lease when safe
- cancel only when the active execution is known not to be writing

### Bad draft

- keep it unpublished
- state the concrete blocking findings
- use `baseline_source=latest` for a targeted repair unless the bad draft itself
  must be ignored
- avoid repeating full discovery when only finance, sourcing, polling, forecast,
  or review needs repair

### Cost discrepancy

- compare draft `agent_metrics`, run document, and `pipeline_metrics` record by
  `run_id`
- check both legacy agent-metrics layouts
- verify `cost_usd` includes search before summing components
- distinguish API spend from GCP compute and from failed attempts
