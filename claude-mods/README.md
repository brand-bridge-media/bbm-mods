# claude-mods

Claude Code **mods** for Brand Bridge Media sessions (LC-1711, epic LC-1074).

A mod is a Claude Code plugin made of *function hooks*: a small TypeScript module that
reacts to session events (a tool call, a prompt, a timer) and can draw a pane, a band
above the prompt, a status line or a toast, or register a tool the model can call.
Business analogy: `.claude/hooks/*.py` are door locks that say yes/no; a mod is a
dashboard bolted onto the cockpit.

## Where a rule lives (LCH-528)

Read this before writing any guard, nudge or policy. `.claude/hooks/policy-placement-nudge.py`
repeats it when a session writes a hook, `settings.json` or a mod manifest here.

1. **A rule about a tool** usable from any repo (MCP, Bash, Skill, Write/Edit) is a **mod** in
   `claude-mods/`, installed at user scope from the `bbm-mods` mirror. This is the default.
2. **A rule about this repo's own files or pipeline** (a path that exists only here) stays a
   **project hook** in `.claude/hooks/`, wired in `.claude/settings.json`.
3. **One mod, one job.** No bundles: each mod is disabled alone (`claude plugin disable <name>`),
   versioned alone and tested alone. A hook fires only on its own matcher, so many small mods
   cost nothing at rest.
4. **Logic may be stdlib Python** in `hooks/<name>.py` with a `--selftest` count line; the mod's
   `register.ts` stays thin through `hooks/py.ts`. Shared files (`py.ts`, `sql_lexer.py`,
   `transcript_reader.py`, `supabase_rules.py`, also under `supabase/tools/`) are byte-identical copies; the
   `claude-mods--mods` job in `tests.yml` fails on drift.
5. **Every mod** prefixes what it says with `[mod:<name>]`, fails open on its own errors, carries a
   `*.test.ts`, and is listed in `.claude-plugin/marketplace.json`.
6. **Merged is not shipped.** See "Shipping a mod".

### Transition fallback (LCH-528, removed 2026-10-20)

While the LCH-528/LCH-531 mods were being installed, `.claude/settings.json` also ran their Python
checks and kept the old `permissions.ask` list. It was removed once `~/.bbm-mods-setup.log` in a
fresh session showed `rc_<mod>=0` for all 11. Mods reach sessions through the account marketplace and
the environment lines below; a project hook that re-runs a mod's check would fire it twice.

### Shipping a mod

A mod reaches new project threads and cloud sessions once it is in the mirror and the operator has run
**Check for updates** on the `bbm-mods` marketplace (see the next section). Environments that install at
user scope or load the live checkout also need two things from the operator (claude.ai → environment →
Edit). Put both in the PR body; the nudge prints them for the mod's name.

- **Setup script**, inside the `{ ... }` block: `claude plugin install <mod>@bbm-mods --scope user; echo "rc_<mod>=$?"`
- **`CLAUDE_CODE_PLUGIN_DIRS`**: append `:/home/user/bbm-infrastructure/claude-mods/<mod>` (this repo's
  sessions then load the live checkout copy).

Order: merge, wait for `mirror-claude-mods.yml` to publish, then save the environment. An install
before the mirror has the mod fails (the setup log, `~/.bbm-mods-setup.log`, shows `rc_<mod>=1`).

### Project threads: the account-level marketplace (LC-2200, 2026-11-17)

claude.ai project threads have no environment, so the two lines above never reach them. They load every plugin
on the operator's claude.ai account instead: at container start the thread downloads them into
`~/.claude/plugins/synced/` and their hooks run. bbm-mods is on the account as a marketplace (claude.ai >
Customize > Plugins > Add > Add marketplace > Add from a repository), so every mod in the mirror reaches every
new project thread with no install step. Measured: 37 of 37 synced, `jira-epic-guard` denied a parentless LC create.

- A marketplace added from a Mac's Claude Code shows on the same page under "On this computer" and does NOT sync.
- Sync runs only when a container starts; a thread open across a mirror push keeps the old copy (`mod-freshness`).
- Regular cloud sessions sync the account copies too, but a `CLAUDE_CODE_PLUGIN_DIRS` copy wins: the debug log
  says `Synced plugin "<mod>" shadowed by local copy <mod>@inline`. No double firing; the environment lines stay.
- The account sync reaches every session on the account. Sessions for the operator's other business turn it off
  with a setup script in their own environment that writes `"syncClaudeAiPlugins": false` into `~/.claude/settings.json`
  (measured: zero synced plugins load). What does NOT work: `CLAUDE_CODE_SYNC_PLUGINS=0` in the environment box (the
  platform launches sessions with its own `=1`, which wins), a project `.claude/settings.json`, and a generic in-mod gate
  (the validator refuses a wrapped `on()`; a `plugin.register` gate cannot judge mods synced in its own batch).
- Every mod's plugin.json carries `"author": { "name": "Brand Bridge Media" }`.
- **The account copy does not follow the mirror on its own (LC-2217, measured 2026-11-18).** "Sync automatically"
  was on, yet the account stayed on bbm-mods 336ea9d for 13 mirror pushes; plugin.json version bumps did not
  help. After merging a mod change, the operator runs claude.ai Plugins > Add > Manage marketplaces > bbm-mods
  `...` > **Check for updates** and confirms "Synced commit" equals bbm-mods `main`. That moved it 336ea9d to
  66a7ddb in one click. `mod-freshness` wakes a thread whose mods lag the mirror or were never loaded.

## Layout

```
.claude-plugin/marketplace.json     <- REPO ROOT. Lists every mod (required at root; see below)
claude-mods/<mod>/
  .claude-plugin/plugin.json        name, version, description, author, "types"
  hooks/hooks.json                  { "modules": ["./register.tsx"] }
  hooks/register.tsx                export const register: Register = (on, options) => { ... }
  types/index.d.ts                  contract for any $.state values (if the mod keeps state)
  tests/*.test.ts                   at least one; CI fails a mod with none
```

Add a mod: create `claude-mods/<mod>/`, then append one entry to
`.claude-plugin/plugins[]` with `"source": "./claude-mods/<mod>"`. CI fails if a mod
dir is not listed.

The marketplace file sits at the **repo root**, not under `claude-mods/`: installing
`owner/repo` looks for `.claude-plugin/marketplace.json` at the root (measured: a
file under `claude-mods/` is not found).

## Mods

| Mod | What | Ticket |
| --- | --- | --- |
| `fleet-tracker` | Dashboard line per cloud session an orchestrator spawns (polls `get_session` every 90 s, wakes the orchestrator on blocked/failed/review_ready/completed, `/fleet` pane). **Auto-tracks** every `create_session` (ticket from the title/brief; `track` relabels). **Stall detection:** a WORKING session with no transcript event for 15 min gets one automatic nudge (`send_message`, priority `next`, no orchestrator tokens); still silent 10 min later, the orchestrator is woken with `STALLED` and the operator gets a toast. Transcript reads happen only when the turn-level `updated_at` is already 15 min old. A wake the host refuses (poll run inside a tool call) is queued and delivered at turn end. **Close-out (LC-1835):** `untrack` now ARCHIVES the child, but only when a fresh, error-free poll shows it COMPLETED or REVIEW_READY (anything else is refused: it may hold unpushed work); an archive error keeps the row with the error, unless the session's own status reads ARCHIVED; `keep_reason` skips the archive and records why), and a row idle in COMPLETED/REVIEW_READY for 60 min gets ONE reminder wake per bucket episode. `open_children` feeds a session-close obligation. **Waiting reminder (LC-1881):** a child in NEEDS_INPUT or BLOCKED is woken again every 20 min until its bucket changes (UNKNOWN does not reset the clock), with the wait time and its `needs_action`; if `needs_action`/`status_detail` names the operator or a human the line leads with `NEEDS YOU:` (the legacy `NEEDS STAN:` is still read in a child's summary, never written) and tells the orchestrator to tell the operator in chat with the session link and set `needs_you=true` (no PushNotification). **Repository trust (LC-1917):** a child stalled on repository trust gets a wake line telling the orchestrator that the child must call `mcp__claude-code-remote__confirm_repository_trust` itself (it acts on the calling session only), to `send_message` it that (priority `next`) if it has not, and to tell the operator to watch for the trust card in the Claude app; `CHILD_NOTE` carves out this one exception to its no-remote-tools rule. A FAILED wake notes that the harness may also have sent a `child-session-event`. `create_session` no longer merges `extra_allowed_tools` (the platform drops the grant). **Waiting on (LC-1975 fix 4):** for a child idle (REVIEW_READY/COMPLETED) on two polls in a row, it reads the child's transcript once per change (`list_events` kinds user) for its watcher mods' own lines (`[mod:pr-ci-watch] Watching ...`, `[mod:workflow-run-watch] Watching ...`, `[mod:dispatch-watch] Watching ...`), drops what the child's watcher already reported finished, shows the rest as `waiting on:` in the pane and `status`, and checks each item itself at most every 3 min (PR merged/closed/CI result via the GitHub MCP, armed PRs only on merge, close or CI failure; workflow runs via `list_workflow_runs`; bridge dispatches are shown but not judged). When an item has been finished 10+ min with the child still idle and no activity since, the orchestrator is woken ONCE with `AWAITED THING FINISHED`. A working fleet costs no extra call. Tools: `mcp__fleet-tracker__{track,note,untrack,status,open_children}`. **Startup blip (LC-1796):** an empty-summary REVIEW_READY or COMPLETED within 5 min of tracking is not a wake, whether the previous poll saw nothing or WORKING; the bucket is held, so a real finish wakes on the next poll with a summary, or after the 5 min. | LC-1711, LC-1834, LC-1835, LC-1881, LC-1917, LC-1796 |
| `child-model-guard` | A `create_session` call must name its model. **Denies** a missing, empty or whitespace `model` (an omitted one silently inherits this session's, usually top-tier, ~3x the cost); **asks** when the model id contains `opus` or `fable` (any case) and the `prompt` lacks the phrase "design judgment" (an unanswered ask refuses); anything else passes silently. Fails open on its own errors. | LC-1917 |
| `ci-preflight` | Before a `git push` leaves the session, runs `scripts/ci/preflight.sh` (schema-drift replica, migration lints, workflow pins) and DENIES the push on a failure; refuses `update_pull_request_branch` while a check is failing or unfinished; warns on a second push to a branch within 10 minutes; after a push, labels the branch's open PR with its risk tier (LCH-615, labels only). See below. | LC-1846 |
| `draft-session` | v2_s6 Draft guard: contract injected from the refresh-agent file, `/draft-done` runs draft-lint, the Draft receipt is blocked until lint passes. Cloud sessions: `draft_pin` tool, and with no service role the lint is dispatched to CI (`stage-6-draft` gate). See below. | LC-1714, LC-1869 |
| `refresh-run-guard` | Fail-closed guards for the refresh run: denies `execute_sql` writes to receipt tables, Bash/Webflow publish paths and bad Webflow item payloads (non-go.livingcozy.com `product-link`; a cleared `null` link only on an update of a product this session proved dead with the canonical dead-link read, LCH-370; Products `main-image`, dropped `lc-deal-pill` spans); tracks Pass A freshness in the status line. **Rule 5 (LC-2297):** a call whose every action is exactly `publish_collection_items` on the Products (`65fa33419d90d967c68a0963`) or Brands (`65fa33419d90d967c68a0965`) collection id, with plain item ids, goes out only when `hooks/catalog_publish.py` gives every item PASS: the item's staged fields as this session read them (one-action `list_collection_items`, after its last Webflow write, under 60 min old) pass `_shared/product_readiness.py` with the Supabase context from the one canonical read the deny prints and a readable `price_verified_at` (Products; its age is noted, never a hold, bbm-work#2894), or carry the required Brands fields with alt text that is not the bare name, and any return, delivery, warranty or swatches text fits the product card's two-line box (`_shared/brand_card_facts.py`, bbm-work#3150). NOT CHECKED blocks. **Rule 6 (LC-2751, operator decision 2026-12-04):** any session may publish the site to its Webflow staging subdomain only: one Webflow MCP call whose only action is `publish_site` on site `5e93308a06600f304cd7d4d7` with `publishToWebflowSubdomain: true`, `customDomains` absent or empty and no `pageId`; anything naming a custom domain (livingcozy.com) and any Bash publish stay denied. Blog Posts, Best Products Data and live site publishes stay a human click. It cannot tell which project a session is in. **WORK-3158 (2026-12-25):** the Webflow rules cover every shape the connector has: `data_publish_tool` and the read and write splits as well as the older combined tools. An update of an item or page that carries `slug` is refused (a create may set one). **Rule 7:** a publish action, or a tool named like one, on a Webflow tool this guard does not know is refused, so a renamed tool fails closed. **LCH-552:** the script-name rule no longer reads "published/publisher/publishing" as a publish script (a `webflow_last_published` column in a python snippet runs); Review by 2027-02-23: false-positive guard, real publish calls and `webflow*publish*` script names stay denied. **LC-2244:** `isLinkOnlyEdit` (a copy of run-state's, same strictness) lets through exactly one `execute_sql` statement, `UPDATE refresh_run_sections SET human_action = jsonb_set(human_action, '{requested,artifact_url}', <one http(s) URL literal>) [, updated_at = now()] WHERE <one row pinned by id, or run_id AND section_key>`; any other column, json path, second statement or loose WHERE is still denied. Review by 2027-02-23: this exemption exists so the operator's Refresh progress tracker never keeps a stale packet link because a refusal had nobody to answer it. | LC-1712, LC-2297, LCH-552, LC-2244, LC-2751, WORK-3158 |
| `run-state` | Band above the prompt (run, stage, next READY section, Pass A age, missing receipts) and a write guard: a receipt write (`write_stage_receipt.py`, `article_audit.py --write-receipt`, or SQL on `refresh_runs.stages` / `refresh_run_sections`) for a BLOCKED section is **denied**; a human barrier (WAITING_STAN), a DONE/IN_PROGRESS/unknown section, an unreadable plan, or several active runs with no pin **asks** (and refuses when nobody answers). READY and FAILED (conductor re-run) pass. A write is judged against the run it names (`--run-id`/`--slug`, or the id in the SQL), else the pinned/only active run; with no active run the guard is inert for writes that name no run (a named run is still judged against its own plan). Supabase MCP server defaults to `Supabase` (userConfig `supabaseServer`). Plan = the conductor's own `evaluate()` on a `refresh_runs` row, read via the Supabase MCP, else (cloud build sessions have no MCP) PostgREST with `SUPABASE_URL` + `SUPABASE_SERVICE_ROLE_KEY`; if neither works it asks, naming every path tried, and refuses when unanswered. An empty active-run list over PostgREST is not trusted as "no active run" (a key that cannot see the table also reads `[]`): it counts as a failed path and asks. Exemptions (see "Receipt guard: plain commands" below) apply only to a plain command. `/run-state <slug\|run_id\|clear>` pins the run. Scope: gates Bash receipt writers and SQL tools only; Edit/Write and other MCP tools are intentionally not gated. Needs the repo checkout as cwd + `python3` with pydantic. | LC-1715 |
| `session-close` | Also lists the `[mod:<name>]` actions it saw (see Callout convention). Learns what a session touched from observed tool calls; `/close-out` (and a wrap-up turn) lists unmet obligations: knowledge INGEST after real work, and a comment on each GitHub issue the session worked on (`WORK`, `HEALTH`, `BBM` keys, read from branches, commits, pull requests and issue edits; comments through the GitHub connector or `gh api`, `hooks/issues.ts`). The refresh steps left the list on 2026-12-25: the spine run does them as jobs and closes itself. Nudge only, $0. | LC-1713, WORK-3052 |
| `pillar-brief-guard` | Enforces the pillar-brief rules in ANY session, on RECOGNISED actions only (tool + argv shapes; a heredoc, grep, echo or commit message that merely names a script, table or workflow is untouched). (1) a GitHub issue created in a brand-bridge-media repo with label `article-idea` (connector `issue_write` method create or `create_issue`, labels read from every shape, an unreadable one fails closed; or `gh api repos/brand-bridge-media/<repo>/issues` carrying `article-idea`, body read from `-f body=`, a body passed any other way is denied) is **denied** unless the body has a `Parent article: <slug>` line AND that slug exists in `public.articles`; on allow it injects the next steps. (2) Selection/writing needs the article's approved `pillar_briefs` row (looked up through `public.articles`, Supabase MCP, default server `Supabase`; userConfig `supabaseServer`/`projectId`). Gated: a `run-heading-research.yml` dispatch with `step=shortlist` **and `apply` true** (unset, empty or false is the workflow's selftest; 1/yes/on count as true; any other value is denied), via the GitHub MCP or `gh workflow run ... -f step=shortlist -f apply=true` (numeric workflow ids count when the inputs say step=shortlist); `product_shortlist.py` / `python -m ...product_shortlist` invocations that carry a target (`--run-id`/`--article`/`--article-id`; not `--selftest`/`--dry-run`/`--render`/`--help`; no target = not a selection); `roster_materialize.py apply` (article read from `--plan`); a Write of a NEW `.md` under `bbm-content/**/articles/` whose frontmatter has `slug:` and `title:`; and the same new article via GitHub MCP `create_or_update_file` (no `sha`) / `push_files`. Shell keywords and grouping (`then do else if while ( { ! nohup exec command`) before the command are seen through. No approved brief, or a lookup that cannot run (no Supabase MCP, SQL error, unknown run, unresolvable article): **deny**, naming the step or the fix ("connect the Supabase MCP so the approved pillar brief can be checked; nothing selects products without it"); never an ask, since an unattended session cannot answer. Only a brief older than 365 days (lookup succeeded) **asks** (refused when nobody answers). (3) `pillar_brief.py approve --by`, `run-pillar-brief.yml` / `gh workflow run run-pillar-brief.yml -f mode=approve -f approved_by=`: the approver must be a configured human (userConfig `approvers`, comma-separated, default `the operator`, case-insensitive); blank, `claude`, `x` are **denied**. `run-pillar-brief.yml` defaults `approved_by` to `The operator`, so leaving it out would attribute the approval to the operator without their say-so: the guard requires it to be named explicitly. `gh workflow run` of either guarded workflow with `--json` is denied (its inputs are hidden). **Not covered:** adding the `article-idea` label to an existing issue; Jira LCC creates (Jira is cancelled; LC-2141 moved this rule to GitHub); Webflow MCP writes; other selection writers (`write_stage_receipt.py`); `gh api .../dispatches`, `curl` or other HTTP dispatches; a workflow numeric id whose inputs are not step=shortlist/mode=approve; scripts run via variables, `$(...)`, `xargs`, `make` or a wrapper script; `--by "$VAR"` (the literal is judged, not its value); `push_files` cannot tell a new article from an update, so any article file in a push needs an approved brief; article files written by other tools (Bash redirects, `git`, editors outside Claude); a Write whose path has no `bbm-content` segment (the checkout directory is named otherwise); a `--selftest`/`--dry-run`/`--render` flag is trusted not to select or write (verified against `product_shortlist.py`: selftest returns first, render is local, dry-run writes nothing). Argparse prefixes of the target flags (`--run`, `--article-i`) count as targets; ambiguous or odd shell shapes err toward a deny; nested `bash -c`/`eval` payloads are followed up to 8 levels deep (beyond that, or through variables, they are not covered). $0. | LC-1731, LC-2141 |
| `prod-deploy-guard` | Denies production deploys and DDL from a session: MCP `deploy_edge_function`, `wrangler`/`supabase` CLI deploys (a shell tokenizer judges each command's argv: wrappers such as `sudo`, `timeout`, `npx`, `bash -c` are unwrapped; `--dry-run` passes), DDL through `execute_sql` (incl. `SELECT INTO`, `explain analyze`). `apply_migration` asks. | LCH-528, LC-421, LC-428 |
| `bulk-write-guard` | Denies `execute_sql` writes that do not bound themselves to 5 rows or fewer in their own text (the statement's own top-level WHERE on an id key of the TARGET table, or ≤5 VALUES rows); larger writes go through `data-changes/`. Calls to the typed `ops.*` functions (LC-2076: `record_slot_rulings`, `set_product_price`, `swap_slot_product`, `retire_redirect`, `undo`, `set_run_article_copy`, `reorder_slots`, `retire_slots`) are the fast path: allowed, and noted in the transcript (op + dry run / APPLY; the other public `ops.*` functions pass as ordinary statements, without the note) with a best-effort line in `~/.cache/bulk-write-guard/ops-calls.log`; an `ops.*` call that also carries a raw multi-row write is still denied. | LCH-528, LC-1683, LC-2076 |
| `spend-delete-ask` | Asks before tools that move money, send an email or delete what a session cannot restore (explicit list in `hooks/logic.ts`; every `mcp__Stripe__*`; since WORK-2876 also Mercury payments and transfers, Insert.Link orders, new Supabase projects and branches, and Gmail send, reply and forward; reads, drafts and labels stay silent; since WORK-3158 also restoring a Webflow site backup, matched by action so that polling the restore stays silent; since bbm-work#3159 also starting a Hugging Face computer, booking a newsletter send and publishing the newsletter site, judged by their arguments so that logs, cancels and dry runs stay silent). Roominate is left to `roominate-order-guard` (the order carries the operator's token ceiling; an ask stalled the unattended order task, LC-2370). | LCH-528, LC-2370, WORK-2876, WORK-3158, bbm-work#3159 |
| `no-browser-as-me` | Denies the chrome-browser / computer-use skills and any Chrome or computer-use MCP server (judged on the server segment, any casing). | LCH-528 |
| `roominate-order-guard` | STRICT, fails closed. Roominate images come only from a queued `pick_images` order (LC-2279). Denies `create_from_product` until this session has claimed a `pick_images` order (`claim_refresh_order('pick_images', ...)` returning an order), and once the next image would pass that order's `approval.limits.tokens` (1K 5, 2K 10 (default), 4K 15; an unknown resolution counts 15). Finishing the order (`finish_refresh_order`) closes it. Every other writer (`create_scene`, `add_product_to_room`, `edit_image`, `make_video`, `publish_to_store`, any new tool) is denied outright. Read-only tools and free `create_product` intake pass. The claim lives in `$.state`, so a container restart forgets it (image calls refused until the task claims again). | LC-2296 |
| `reply-footer-check` | Blocks the turn's end once when the reply does not end with a tracker footer from the operator's preferences: `Noted separately: nothing found.`, `Noted separately: nothing filed (<N> minor, below the bar: <words>).`, or a bare `Noted separately:` header followed by bullets `- <KEY, lcc_issues row or GitHub issue> (<name>) · <epic> · now \| this week \| someday · <why>` / `- Deferred: <KEY or GitHub issue> until <trigger>`; or when a ticket in it was never touched by a Jira or GitHub call. v0.2.3 (LC-2141, 2026-12-20): a GitHub issue is a markdown link to `github.com/<owner>/<repo>/issues/<n>` or `<repo>#<n>`; it counts as touched when a GitHub MCP call or `gh api` command names it or its result contains its URL, and an old Jira key counts when a GitHub result quotes it (a migrated issue's `Migrated from LC-n` line). The old one-liner (`Noted separately: Nothing` / `<KEY, KEY>`) was accepted until 2026-11-30 (`LEGACY_UNTIL`) and is now accepted only in Stature sessions (working directory names `stature`). In a project thread it reads the turn's LAST `mcp__hearthbot__post_message` text (the only reply the person sees), not the trailing text; a turn ending in `no_reply_needed` is not checked; CLI sessions fall back to the trailing text. Review by 2027-02-23: the footer must be checked on the text the person actually reads. LC-1974 (v0.2.2): `stop_hook_active` is no longer trusted as "I already fired" (another mod's Stop block made this check skip itself unfired); only this mod's own callout in the turn's feedback row bounds it. | LCH-528, LC-2172, LC-2206, LC-2141 |
| `knowledge-superseded-check` | After a read of `knowledge_memories`/`knowledge_articles`, names superseded rows and their replacements; nudges a query that skips `is_active`/`superseded_by`. Nudge only. | LCH-528 |
| `session-title-nudge` | Session-start reminder of the `<KEY> — <summary>` naming rule (KEY = `WORK-<n>` bbm-work, `HEALTH-<n>` bbm-health-issues, `BBM-<n>` bbm; untracked `<track desk>-TBD`; no project `NOTRACK`); rename reminder when an issue is created in one of those repos (GitHub connector `issue_write` create, or `gh api repos/brand-bridge-media/<repo>/issues`). Jira keys are no longer suggested (bbm-work#2911, operator's preferences paste 2026-12-21). Silent in project threads (`CLAUDE_CODE_ENTRYPOINT=remote_projects`), whose titles follow the project's own rules. Nudge only. Review by 2027-02-23. | LCH-528, LCH-794, LC-2141 |
| `track-doorbell` | The cross-track request board's doorbell (LC-2257). A row cannot wake a session, so the board's functions (`ask_track`, `respond`, `follow_up`, `rule_on_request`) return who to ring. After an `execute_sql` result carrying a `ring` or `ring_back` for a session, it says: send_message that session now, then `mark_delivered`; a `tell_operator` becomes a NEEDS YOU. On Stop it blocks the turn's end ONCE when this turn rang and no send_message reached that session. A worker desk is never rung (the 5-minute tick starts its workflow). A ring cannot cross Claude projects ("not found"), so every note also says to record `mark_delivered(id, false, 'cross-project: ...')` and rely on the other side's board sweep (LC-2278). A desk with a doorbell (LC-2326) is rung by the board itself, so its `ring`/`ring_back` is `kind: doorbell` with no session: the mod only tells the session to give the user the board's one line ("Posted as request #N for <desk>; their doorbell rings them within minutes.") and never asks for a send, a `mark_delivered` or "inactive"/"board sweep" wording (LC-2378). Fails open. LC-1974 (v0.2.2): `stop_hook_active` is no longer trusted as "I already fired" (another mod's Stop block made this check skip itself unfired); only this mod's own callout in the turn's feedback row bounds it. | LC-2257, LC-2278, LC-2378 |
| `refresh-status` | UserPromptSubmit-style (`prompt.submit`): a prompt starting `refresh status` (any case) reads `public.v_refresh_status` through the session's Supabase MCP and attaches every monitored run's `status_table_md` with the order to show it verbatim; a stale run gets a STALE line. No rows: "No refresh is being monitored." A failed read: NOT CHECKED with the reason; it never invents a row. Logic and selftest: `hooks/refresh-status.py`. Shipping needs BOTH environment lines (the plugin dirs list is explicit per mod). | LC-2020 |
| `skill-copy-guard` | Denies Write/Edit under `.claude/skills/` (byte copies of claude-skills). | LCH-528 |
| `bbm-skills-loader` | Skill only, no behaviour. Carries the `bbm-skills-loader` skill to claude.ai chat, Cowork and project threads, where it reads the owning skill from `brand-bridge-media/claude-skills` main on demand. This folder is the skill's ONE source (it moved here from claude-skills); it replaces the hand-uploaded claude.ai card. Its `hooks/register.ts` is empty only because `claude plugin test` needs a module; `hooks/check_skill.py --selftest` checks the SKILL.md. Needs no environment lines: Claude Code sessions on a BBM repo already load the real skills from `.claude/skills/`. | LC-2227 |
| `correction-needs-check` | Advisory only, never denies: when a session writes down a correction (a `lesson`/`preference` knowledge memory, a new CLAUDE.md "Why this rule exists" block, a skill rule naming an operator decision or correction, a `type: feedback` memory file) and the text has no `Enforced by:` or `Not checkable because:` line, asks it to name the check (an `infra/corrections.json` entry, ideally with a `check` block) or the reason none can. Will move to ask only after a person has read its first real firings. | LC-2151 |
| `decision-owner-check` | Separation of duties (operator decision 2026-12-05): only the track that owns a decision asks the operator for it; a track waiting on another says at most `Waiting on <track>: <what>`. Reads a project-thread reply or decision card before it posts (`mcp__hearthbot__post_message` / `edit_message` / `request_decision`) and a terminal session's final reply (Stop). Flags an ASK sentence (NEEDS YOU paragraph, decision card, or a decision word) that names ANOTHER track (name, desk slug, epic, channel from `hooks/tracks.json`, a copy of `infra/track-desks.json` its selftest compares) with a relay cue ("<track> needs your yes", "<track>'s decision", "on behalf of <track>"). Own track = the project channel in the session-context block. Never flags `Waiting on` lines; hand-off notes are no longer excused (retired 2026-12-20, the board replaces them). Mode in `hooks/mode.json`: **shadow** until the review on 2027-01-03 (bbm-work#603; `mode.json` still says 2026-12-19): a note rides along, the reply still posts, and each would-be refusal is logged to `~/.claude/decision-owner-check.jsonl` and `public.guard_events` (bbm-work#2873). Then enforce (refuse once, an identical retry goes through) or cut. LC-1974 (v0.1.1): `stop_hook_active` is no longer trusted as "I already fired" (another mod's Stop block made this check skip itself unfired); only this mod's own callout in the turn's feedback row bounds it. | LC-2771 |
| `thread-reminder-guard` | A project thread that schedules its own wake-up for a later day must also show it with `set_thread_reminder` (eight threads had not on 2026-12-25). **Miss** = this session is an unresolved project thread, its nearest one-shot wake-up is more than 12 h away, no reminder for the thread is ahead, and it is not waiting on the operator (open decision card, or a last reply that asks). Reads the server each time (`get_session`, `list_threads`, `list_triggers`; a reminder is stored there as a task bound to the coordinator), so compaction, restarts, a cancelled reminder and one the coordinator set all read right. Advice beside the `send_later` / `create_trigger` result in every mode; at the turn end `hooks/mode.json` decides: **shadow** (now) writes one `would-block` row per wake-up to `guard_events`, enforce refuses once per wake-up. Review 2027-01-08. An unreadable source is NOT CHECKED (a `note` row), never a block. The turn end is judged at Stop and at hearthbot's `no_reply_needed`, because a Stop block after that call is ignored (measured live 2026-12-25). | WORK-3154 |
| `oversized-file-nudge` | Advisory only, never denies: on Write/Edit to a source file already over the size limit, adds the strangler-rule reminder and asks for a bbm-work split issue (the CI gate is `file-size-ratchet`). | LC-1983 |
| `dispatch-watch` | After a dispatch through the `github-dispatch` bridge (the session has no GitHub access to the target repo), sends the bridge's read-only `status` request every minute and wakes the session when the run finishes, never registers (6 min) or runs past 90 min; a finish under 2 min carries the did-nothing warning (memory 1440431b). Replaces "schedule a check-in and wait". Reports `{active, finished}` keys (`dispatch:<workflow>`) through `mcp__dispatch-watch__watching` for `unwatched-job-guard`. **Restart (LC-2043):** the watch list is saved to the mod's store with the session id after every change; on session start a list saved by the same session is restored and polled at once (a missed event is delivered then, stamped late), and the poll timer is restarted at every turn end while watches are open. Another session's list is never restored. | LCH-528, LC-1879, LC-1975, LC-2043 |
| `mod-freshness` | Mods load once, when a container starts; a session left open across mod merges keeps the old code (2026-10-22: a pre-#1979 fleet-tracker with no auto-track and the old phone-push wording). At session start it fingerprints every loaded bbm mod (installed `@bbm-mods` copies; a `CLAUDE_CODE_PLUGIN_DIRS` checkout copy wins), then hourly fetches the mirror (`--depth 1`, into its own `~/.cache/mod-freshness`, never the plugin manager's clone) and compares each mod file by file. A mod that changed upstream wakes the session **once**, naming the mod and the mirror head, and tells it to give the operator the NEEDS YOU banner: start a fresh session. A mirror it cannot read is one NOT CHECKED toast, never "fresh". Does not reload anything (a bad release would reach every open session at once). Logic and selftest: `hooks/mod-freshness.py`. | LC-1711 |
| `supabase-guard` | Supabase exposure rules before SQL runs or a migration is written (`execute_sql`, `apply_migration`, Write/Edit/MultiEdit of `supabase/migrations/*.sql`, judged on the file after the edit). Blocks **R1** table without RLS, **R2** view without `security_invoker` (OR REPLACE without it resets it), **R3** `SECURITY DEFINER` without `SET search_path` or `REVOKE ... FROM public, anon, authenticated`, **R4** `GRANT` to anon/authenticated without `-- supabase-guard: allow-grant <object> -- <reason>`. Warns **R5** function without `search_path`. Each rule reports PASS / BLOCK / WARN / NOT CHECKED with a reason; the rule list is data (`supabase_rules.RULES`). Logic is `supabase/tools/supabase_rules.py` (byte-identical copy), which the `supabase_rules` check in `quick.yml` also runs. | LCH-531, LCH-530, LCH-104 |
| `pr-ci-watch` | A session must not depend on GitHub's PR events alone to learn its CI finished (2026-10-22: #2041's required review failed at 17:33Z; the events never arrived, the check-in was 50 min out, the session sat idle). After a successful `git push` (the branch's open PR, found through `list_pull_requests`), a `create_pull_request`, or the `watch_pr` tool, it reads the PR's head and check runs every 2 min through the GitHub MCP. It wakes the session **once** when every check on the pushed head has finished and the same picture is seen twice (late-registering runs), naming failures; also when nothing registers in 15 min, CI runs past 60 min (once), the PR merges or closes, or 5 reads in a row fail. The previous head is not mistaken for the push for 10 min. A second wake when GitHub events also arrive is expected and cheap. **Armed PRs (LC-1975):** after `enable_pr_auto_merge` (or `watch_pr` with `armed: true`) a green PR is not done: the watch stays until it merges, and if it is green but not merged 30 min later it wakes with the reason (merge-train eviction status or, since LCH-614, the Mergify queue state, `mergeable_state` dirty/draft/blocked, the newest train or queue comment), again every 30 min, giving up after 3 with NEEDS YOU. A new head restarts the CI watch; a push keeps the PR armed. **Queue (LCH-614):** adding the `queue` label (`issue_write` with `labels` containing `queue`) arms the watch like `enable_pr_auto_merge` does; Mergify's own `Mergify Merge Protections` (neutral by design) and in-progress `Mergify Merge Queue` checks are read as queue state, not CI, and a failed queue check reads as a dequeue. **Dequeue wake (LCH-614, LCH-645):** a `dequeued` label on the PR, or a finished `Mergify Merge Queue` check that failed or asked for action, wakes the session ONCE per head and reason with `Mergify dequeued: <reason>` and the re-queue steps from `.github/MERGE-QUEUE.md`, armed or not, and the watch continues; a live queue run (re-queued) silences it, and the failed queue check is no longer also reported as a CI failure. `mcp__pr-ci-watch__watching` reports `pr:owner/repo#N` keys. **Trunk:** it reads Mergify's queue state only, not Trunk, the primary queue since 2026-11-16, so a Trunk eviction is not named; to watch a PR to merge, use `watch_pr` with `armed: true`. Its stuck wake still speaks of auto-merge and the Mergify `queue` label: on a Trunk PR, never add that label or arm auto-merge; read Trunk's comment on the PR instead. **Restart (LC-2043):** the watch list is saved to the mod's store with the session id after every change; on session start a list saved by the same session is restored and polled at once (a missed event is delivered then, stamped late), and the poll timer is restarted at every turn end while watches are open. Another session's list is never restored. | LC-1896, LC-1975, LC-2043 |
| `workflow-run-watch` | dispatch-watch's twin for workflows a session starts or re-runs straight through the GitHub MCP (`actions_run_trigger` `run_workflow` / `rerun_workflow_run` / `rerun_failed_jobs`; refresh-run.yml cannot start this way, see below). Polls the run every minute (`actions_list` for a new run created after the start, `actions_get` for a re-run's new attempt) and wakes the session when it finishes (a finish under 2 min carries the did-nothing warning), never registers (6 min), runs past 90 min (once), or 5 reads in a row fail. `mcp__workflow-run-watch__watching` reports `run:owner/repo:<workflow\|run id>` keys. **Restart (LC-2043):** the watch list is saved to the mod's store with the session id after every change; on session start a list saved by the same session is restored and polled at once (a missed event is delivered then, stamped late), and the poll timer is restarted at every turn end while watches are open. Another session's list is never restored. | LC-1975, LC-2043 |
| `refresh-start-path-guard` | Refresh runs have ONE start path, the `github-dispatch` bridge (operator decision 2026-10-22, LC-1902), so dispatch-watch follows every one. **Denies** `actions_run_trigger` `run_workflow` of `refresh-run.yml` and shell starts (`gh workflow run refresh-run.yml`, a POST to `.../actions/workflows/refresh-run.yml/dispatches`), naming the bridge call. A start by numeric workflow id is looked up (`actions_get get_workflow`) and denied when it is refresh-run.yml or the lookup fails (shell starts by numeric id are denied: use the file name). Re-runs and cancels of an existing run pass. 2026-10-31: the LC-1935 child started it directly and nothing watched its 44 s did-nothing run. | LC-1975 |
| `refresh-order-guard` | A refresh ORDER job is answered only by the program that owns the order (Refresh Engine Map; operator decision 2026-12-01). The spine already reads nothing else (LC-2682, `refresh-spine/answer_gate.py`); this is the in-session early warning. **Denies** `record_refresh_step`, `set_refresh_run_job` or `mark_hand_work` (Supabase `execute_sql`, positional or named arguments, or a shell PostgREST `/rpc/` or client `.rpc('<fn>', ...)` call) that sets an order job to `done` or writes a receipt with an `output` onto it. Order keys are DATA: every job with kind `order` in `refresh-spine/work_lists.json` of the clone (`BBM_INFRA_PATH`, the session root, or `<root>/bbm-infrastructure`); no clone, or a key, status or body it cannot read = a NOT CHECKED note, never a silent pass; a deny anywhere in the command wins. A re-send (`ready`), `blocked`, `skipped`, `working` and any non-order job pass. **Asks** on `ask_track` / `respond` / `follow_up` whose text carries a heading list for a run (`Best Overall` plus two more `Best ...` headings, plus a run id or slug). 2026-12-01: on velvet run 305eab3b a thread hand-built heading sets and SEO sent its headings as board request 405. Shadow (would-deny / would-ask notes and toasts, the call runs) through 2026-12-04 UTC, then enforces by itself (`SHADOW_UNTIL` in `hooks/logic.ts`). Review the reason by 2027-03-01. Fails open. | LC-2683 |
| `unwatched-job-guard` | The net under the watchers. Records every successful start (bridge dispatch, `actions_run_trigger` start or re-run, `enable_pr_auto_merge`, and shell `gh workflow run` / `gh run rerun` / `gh pr merge --auto` / REST dispatches). At turn end (`classic.Stop`) it asks each holder's `watching` tool: active = held, finished = dropped, anything else (holder not loaded, not watching, or a shell start no mod follows) is **unwatched**. In a session another session created (`ccr.parent_session_id`, copied from no-ask-in-child) an unwatched job **blocks** the turn's end, naming the job, why and the fix (watch it, `send_later` a check-in, or `mcp__unwatched-job-guard__release` with what was seen); at most 2 blocks per job, then the turn may end (toasted). A check-in (`send_later`, `create_trigger`, `ScheduleWakeup`, `Monitor`, `CronCreate`) after a start holds it. A top-level session, or an unreadable signal, is never blocked: toast only. | LC-1975 |
| `idle-backstop-guard` | Stop guard (LC-2043). Blocks a turn's end while the session has an open fleet child (`mcp__fleet-tracker__open_children`, bucket not COMPLETED/ARCHIVED) or an active item in `pr-ci-watch` / `dispatch-watch` / `workflow-run-watch` (`watching`) and no SERVER-SIDE check-in fires within 35 min. Only `send_later` and `create_trigger` made in this session count (a delay is counted from when the call was made, a spent one is ignored; a trigger that spawns a new session or targets another session does not wake this one). `ScheduleWakeup`, `CronCreate` and `Monitor` do not: they run in the process whose timers stop. The block names the exact call (`send_later`, `delay_minutes 30`, a ready message). **Only a top-level session is blocked**: a child gets a NOT CHECKED toast (its parent's tracker polls it, `unwatched-job-guard` covers its starts, and `send_later` raises a prompt nobody answers there). **Fail open:** an unreadable source, a `get_session` that does not answer, a crash, or 3 refusals in a row release the turn with a `NOT CHECKED` toast; every run writes a receipt line `PASS\|BLOCK\|NOT CHECKED: reason` to the debug log. Decisions and 79-check selftest: `hooks/idle-backstop-guard.py`; `register.ts` only records check-ins and gathers facts. Not covered: a `delete_trigger` after the check-in is made (it still counts). **Owner rule (LC-2167):** a session leaving an open deliverable (fleet child, active watch, or a PR it opened and has not seen merged or closed, read from the transcript) must end with a final reply carrying `Next owner: <who and when>`, or the operator's written abandon (`ABANDONED BY OPERATOR` plus a `> quote`). Mode is data, `hooks/owner-rule.json` (off / shadow / enforce): it shipped in **shadow** (toasting `SHADOW owner rule would block: ...`, never blocking) and has been **enforced since 2026-11-17** (operator decision, after a real-thread replay showed 0 false blocks); the kill switch is setting the mode back to `shadow` or `off` in a one-line PR. Same escape paths as the check-in rule (abandon quote, 3-refusal release, child never blocked, unreadable = NOT CHECKED). In a project thread the reply is the last `hearthbot post_message` of the turn (a trailing text line is unseen); a turn that ends silent with `no_reply_needed` keeps the owner from the last reply posted; a PR the merge queue merged counts as closed once a GitHub event says so. `python3 hooks/idle-backstop-guard.py --replay <transcript.jsonl>` prints the rule's receipt at every past turn end of a real session: the evidence that cleared the switch to enforce. In-flight issues are not read per turn; `scripts/ci/stale_stories.py` lists them from `bbm-work` across every track epic twice a day. **Pending check-ins (LC-2061):** before a BLOCK stands it reads the server's list of enabled scheduled tasks (`list_triggers`, up to 3 pages) and counts any bound to this session that fire inside the window, so a check-in armed in an earlier turn or before a restart is not demanded again. | LC-2043, LC-2167, LC-2061 |
| `image-weight-guard` | Catches an oversized image BEFORE it is loaded into Webflow. On `data_cms_tool` `create_collection_items` / `update_collection_items` (image objects with a `url`, image-extension or image-named URL strings, `<img src>` in rich text) `asset_tool` `upload_image_by_url` and `data_assets_tool` `import_image_from_url` (any MCP server name exposing them), probes each image's headers (HEAD, falling back to a `Range: bytes=0-0` GET) and **blocks** when Content-Length > 400 KB or the type is not `image/webp`, `image/avif`, `image/svg+xml`. **Asks** (NOT CHECKED, never a silent pass) when size or type cannot be determined, a URL is relative or non-http(s), more than 40 images are in one call, or a probe runs out of time. `data_assets_tool` `create_asset` opens a file upload and carries only a file name: an image that is not WebP/AVIF/SVG by its extension is blocked, one that is asks, since its size is unknown; other files pass. The block message names the fix: route the image through `generated-image-intake` (`article_hero`, `product_card`, `bpd_slot`) or compress to WebP under 400 KB. Not covered: images referenced only by `fileId`, Designer-API image tools, headers that lie. Logic and selftest (stubbed probes, no network): `hooks/image-weight-guard.py`. | LC-1883, WORK-3159 |
| `where-we-stand` | Delivers prior art at the moment it matters (LC-1893). On a RECOGNISED shape only: an `issue_read` (or `gh api`) of a bbm-work or bbm-health-issues issue (about to state a ticket's status), a SELECT on `pipeline_health_log` / `cron.job*` / `net._http_response` naming a job or error class (diagnosing a recurring problem), or a SELECT on `refresh_runs` / `articles` naming a slug or run id (stating an article's status), or a column / constraint lookup on a named table (about to add or trust a field; bbm-work#437), it looks the topic up read-only and injects ONE card: **know** (active memories and articles, supersession chains walked to the terminal node) / **state as of the date** (each ticket's status, last update and NEWEST comment with its date) / **verified, not verified or conflict** (cited PRs merged into main, the article's last-published date, the newest `refresh_runs.status`, `schema_migrations`, deployed function version), every disagreement named ("ticket says Done, PR #n not merged"). Four single-job checks, each with its own PASS / BLOCK / NOT CHECKED receipt; NOT CHECKED never reads as verified. Limits: once per topic and three cards per session, and nothing for a topic the session already read in the knowledge tables. Read-only: SELECTs, `list_edge_functions`, `issue_read`, `pull_request_read`. Uses the session's own Supabase and GitHub MCP servers, so it needs no new credential, Edge Function or cron. **Built by code, not written by a model:** every line is a raw read (a comment quoted verbatim with author and date, `merged=true sha=...`, the last-published timestamp, the cron schedule); every fact carries its date and is flagged `STALE` past 14 days; a conflict lists both sides with dates and says "production wins ties (CLAUDE.md section 6)", never picking one. Three more ways in: the session's own ticket (from its branch name) at session start, the `lookup` tool on demand (`mcp__where-we-stand__lookup`), and the **backstop**: a `Stop` hook (`wws_gate.py`, modelled on reply-footer-check) that sends a reply back ONCE when it states a ticket's status, or says something is published / merged / deployed / live, with no card for that subject in the session (a sentence that says "not checked" is not a claim). Fails open. The three historical cases are a permanent CI regression test (`hooks/wws_regression.py`, fixtures in `tests/fixtures/`). LC-1974 (v0.2.2): `stop_hook_active` is no longer trusted as "I already fired" (another mod's Stop block made this check skip itself unfired); only the status gate's own callout (the NEEDS YOU guards are not affected, they never consulted it) in the turn's feedback row bounds it. | LC-1893 |
| `investigation-log` | Stop hook (LC-1962). Counts page-level analytics reads in the session's main-thread tool calls: `execute_sql` SELECTs on `gsc_page_daily` / `gsc_page_query_daily` / `gsc_page_performance` / `rank_watch_results`, `cloudflare_web_vitals_daily` with a page filter, `link_clicks` with `source_page`, the `ga4-traffic-sources` events mode, `net.http_get` to livingcozy.com; DataForSEO `serp_*` and keyword tools; Ahrefs `gsc-*` and `rank-tracker-*`. At 3 or more with no `log_page_investigation` / `update_page_investigation` call, blocks the reply **once** per session (marker file per `session_id`, `stop_hook_active`, and a transcript check) asking for the log, an update to an open one, or one line on why it was not an investigation. Not counted: reads of `page_investigations`, `page_investigation_hypotheses`, `v_page_timeline`; writes; subagent calls. Fails open. v0.1.1: `stop_hook_active` is no longer trusted (another mod's block made this one pass unfired); only the mod's own marker bounds it. Every run appends one receipt line to `~/.investigation-log-runs.log` (`<UTC time> session= active= reads= kinds= log_call= marker= decision=block\|allow\|skip:<why>\|error:<msg>`; trimmed to the last 2,000 lines past 5,000): read it with `tail ~/.investigation-log-runs.log`. Guidance owner: `analytics-reporting` (Page performance investigation protocol). Logic and selftest: `hooks/investigation-log.py`. | LC-1962 |
| `lch600-review-gate` | Operator decision (2026-11-17): every change to how code is tested, merged or deployed is reviewed by LC-2484 (the Deploy and CI speed desk) before its PR opens. On GitHub `create_pull_request`, and `update_pull_request` that takes a PR out of draft (head, title, body and files read through the connector), it reads what the PR changes (`--name-status` and `-U0` hunks from the local clone, or the PR's patches) and applies the repo's rules in `hooks/paths.json` (`gate`; `new_ok` dispatch-only workflows; `append_ok` rules `selftest_block`, `json_grow`, `lines`, `dispatch_only` (an edited `test-*`/`run-*` workflow that stays dispatch-only with the same `runs-on`, LC-2207 board request 238); `derived` generated files; `ask_seconds`; keyed by `owner/repo`, with a `default`). If a gated change remains, the PR body needs `LCH-600-Review: request <id> closed` and this session must have read that row of the cross-track request board (LC-2257; an `execute_sql` of exactly the read query the mod prints, for that id, showing track `ci-speed`, status `closed`, the desk's newest verdict `accepted` or `ship_after_fixes` written by a session other than the asker, and the request's ticket named in the PR title or `lc<N>-` branch; or an operator close), or `LCH-600-Review: skipped <reason>`. The board keeps the conversation, the clocks and the 3-answer cap, so the mod counts no rounds (LC-2265, operator decision 2026-11-19; it read Jira comments before). Title starting with an exempt key or a branch `<key without dash>-` is exempt: the keys come from `hooks/exempt.json` (`prefixes`: whole projects, shipped as `LCH` and `HEALTH` (bbm-health-issues incident fixes, a `HEALTH-<issue#>` title or `health<N>-` branch; board request 363); `keys`: exact tickets, so LC work of the speed program can be listed without exempting every LC PR; a bad file falls back to `LCH` only; LCH-794). The epic moved to LC-2484 on 2026-11-23 (old keys redirect); the epic and its children are in `keys`; `LCH` stays in `prefixes` until the 2027-02-23 review so in-flight lch branches stay exempt; the bbm-mods marketplace then needs Check for updates. Review by 2027-02-23: the speed program's own work is exempt because it is the review desk's backlog. `mode` in paths.json is `enforce` (denies; `shadow` adds a `SHADOW would-deny` note and toast instead). Only `bash_mode`, the `gh api` PR path (LC-2209), is still `shadow`, until 2026-12-27; the selftest fails after that date if it is unchanged. `--replay --since <date>` counts would-denies over past merges. Fails open; a diff it cannot read is a NOT CHECKED note. The recorded board reads are saved to the mod store with the session id so they survive a container restart (LC-2242); one fresh read of the row also restores them. Protocol: `.github/MERGE-QUEUE.md`. Reviewed by LCH-600 on LC-2207 before shipping. Logic and selftest: `hooks/lch600-review-gate.py`. **Plan stage, the building permit (LCH-744, operator decision 2026-11-19):** on Write/Edit/MultiEdit/NotebookEdit of a file that `gate` lists and no `new_ok`/`append_ok`/`derived` rule covers (a TS path pre-filter keeps ordinary edits from starting Python), denies the edit until the `ci-speed` desk approves the session's PLAN: this session read a `ci-speed` board response with verdict `accepted` or `ship_after_fixes` (newest read wins), or wrote a GitHub issue comment starting `Skipping LCH-600 review: <reason>` (urgent fixes; on a bbm-work or bbm-health-issues issue only; connector `add_issue_comment`, counted when it returns the comment's id, or ONE plain single-line `gh api repos/brand-bridge-media/<repo>/issues/N/comments -f body='...'` command (optional leading `cd <dir> &&`; anything chained, piped, commented or substituted, a heredoc body or `--input` never grants), counted only when its output is that comment with a matching `html_url`; it was a Jira comment until LC-2141, bbm-work#2909). The deny says the next step (post, or wait and read the answer). `plan.mode` in paths.json: `enforce` (shipped); `shadow` is the kill switch (one note per session). Logic and selftest: `hooks/plan_stage.py`. **Which list decides (bbm-work#2874, operator decision 2026-12-24: keep the permit, stop needless asks):** before either stage holds anything, main's current `paths.json` is fetched and decides, as in the CI step; the copy built into the mod decides when main cannot be fetched or holds a setting this version does not know, and the hold message says which list was used. A `No review needed` desk answer is neither a permit nor a review. Logic, selftest and the desk's first-step command: `hooks/rules_source.py`. A new gate pattern outside `MAYBE_GATED` in `register.ts` still waits for the mod refresh. Review by 2027-02-23, with the gate: it exists because 53 of the 63 plans it still covers needed changes (2026-12-23 count). | LC-2207, LC-2265, LCH-744, LC-2141 |
| `issue-read-before-write` | Refuses a comment, edit or close (`add_issue_comment`, `issue_write` method update, `update_issue_status`, or `gh api` POST/PATCH on `repos/brand-bridge-media/<tracker>/issues/<n>`) on an issue in the four tracker repos (bbm-work, bbm-health-issues, bbm, bbm-content) whose comments this session has not read (`issue_read` method `get_comments`, or a `gh api` GET of `.../issues/<n>/comments` with the number written out or in a `for n in 12 13; do` loop, earlier in the session or earlier in the same command; the session's own comment counts too). Reads are saved to `$.store` with the session id, so a container restart does not forget them. A Python script, a saved file or any other variable is not seen, and the refusal says so (WORK-2932). PR comments and other repos pass. Successor of `jira-read-before-write` and its repo hook twin `jira-write-needs-read.py`, both retired 2026-12-20 (operator decision on the audit card). **Shadow** (a would-deny note and toast, the call runs) through 2027-01-03 (`SHADOW_UNTIL` in `hooks/logic.ts`), then enforced. Review the reason by 2027-03-20. Fails open. | LC-1496, LC-2141, WORK-2932 |
| `slowness-report` | Change-to-live clock (epic LC-2484, formerly LCH-600). Starts a clock on every PR a session opens (`create_pull_request`, or, since WORK-3159, an open PR under 30 minutes old that the session subscribes to, which is how a PR opened with `gh api` shows itself; that PR is read, and its occurrence written, with `gh`) or arms (`enable_pr_auto_merge`, timed from the PR's `created_at`); polls every 3 min; once, past 30 min unmerged, wakes the session with the PR's check-run picture and asks it to MEASURE where the time went and call `mcp__slowness-report__report` (subject, stage, cause, evidence, fix). **Never creates an issue** (operator decision 2026-11-05): it adds one dated `SLOWNESS OCCURRENCE` comment with the PR reference on the GitHub issue that owns the cause (`CAUSE_TICKETS` in `hooks/logic.ts`; since LC-2141, 2026-12-20, every stage goes to the change-to-live log [bbm-work #2893](https://github.com/brand-bridge-media/bbm-work/issues/2893) until the ci-speed track names an open fix issue, because the old Jira owners LC-2484, LCH-618 and LCH-697 have no open GitHub twin), so recurrence is the comment count per stage. Before writing to a named owner it reads the issue's state through the GitHub connector (`github` or `GitHub_Custom`): a closed owner sends the occurrence to the log with a `Routing:` line naming the stale entry (an unreadable state keeps the owner and says NOT CHECKED). `cause_ticket` takes `owner/repo#N`, `repo#N`, an issue URL or WORK-n/HEALTH-n; a Jira key is refused. One PR is one occurrence. `/slow [what]` does the same on the operator's demand. Known limit: the clock stops at merge, not deploy. | LCH-600 |
| `price-freshness` | Operator decision (2026-11-18, LC-2245): a refresh never checks a price. When a run's final picks are recorded, Catalog & Prices refreshes every price older than 1 day and stages it in the CMS (queue: LC-2246, enqueued in the database so headless runs need no mod). This mod is the chat side: `refresh prices for <article>` (slug or livingcozy.com URL) or `mcp__price-freshness__request` asks the queue on demand; the session is woken once every PRID is final (`PRICES READY`, or `PRICES DONE WITH FLAGS` with flagged PRIDs first; `PRICES NOT DONE` past 45 min); a queue that cannot answer is `NOT CHECKED`, never ready. Inside a refresh it WARNs (never denies) on a hand price check of a brand page. Fails open. | LC-2245, LC-2246 |
| `pipeline-change-nudge` | Advisory only, never denies: on the first Edit/Write in a session to a delivery-pipeline file of this repo (workflows, `scripts/ci`, merge-queue config, required-check list, pipeline register), says to read `.github/PIPELINE.md`, write the PR's Pipeline change statement and check that no other pipeline change is in flight. | LCH-676 |
| `t2-evidence-fill` | When a session opens or edits a T2 PR on this repo, inserts the `## Evidence` section if missing, fills Tests from the session's test runs, and refuses to mark the PR ready while a slot is empty. A PR opened with `gh api` is read once the session subscribes to it and its gaps are named. See below. | LC-2156, bbm-work#3159 |

### Mods that still read Jira (LC-2118)

Jira was cancelled on 2026-12-21. `reply-footer-check` and the project hook
`jira-proposal-needs-knowledge.py` still match Atlassian calls (bbm-work #2890, #2892, #2910).
`jira-write-needs-read.py` is gone; the `issue-read-before-write` mod does that job on GitHub.

### where-we-stand (LC-1893)

Why: the knowledge existed three times and nothing delivered it at the moment a session was diagnosing or stating a status
(2026-08-10 `cron_http_failure`; 2026-09-14 LC-1345 quoted from its title; 2026-10-20 an article called "not published" from a stale
ticket and a stale task list). CLAUDE.md section 1 says to read first; this reads for the session and checks the reply.

Home, and why: **stdlib Python inside the mod directory, run through the session's own Supabase and GitHub MCP servers.** An Edge Function
would need a deploy (forbidden outside a merged PR), a service-role key a cloud session does not have, and a cron to be useful;
Tickets are GitHub issues since Jira was retired (bbm-work#3089): `WORK-n` is read from `bbm-work`, `HEALTH-n` from `bbm-health-issues`, the issue first and then the
LAST page of its comments. The issue is read before the knowledge tables, because an old lesson names the retired Jira key (`Migrated from LC-n`,
the issue's first line) and a new one may share only words with the title (`knowledge_capture_similar`, active lessons only).
A memory found by likeness only is shown and never adds a ticket or a PR to read. Internally the ticket receipt keeps the name `jira`; the card prints `issue`.
Cost per card: 2 `execute_sql` (knowledge, production), two `issue_read` per ticket, at most one `list_edge_functions` and five `pull_request_read`; zero model calls; the card is about 1.8K tokens
(7 KB), re-read on later turns like any context.

| File | One job |
| --- | --- |
| `wws_trigger.py` | WHEN: a bbm-work / bbm-health-issues issue read, a column or constraint lookup on a named table, a SELECT on an alert/cron surface naming a job or error class, a SELECT on `refresh_runs`/`articles` naming a slug or run id. A knowledge read is the opposite signal (prior art already being read) |
| `wws_checks.py` | four sources, four receipts: `knowledge`, `jira` (the GitHub issue; printed as `issue`), `github`, `production`, each PASS / BLOCK / NOT CHECKED. NOT CHECKED never reads as verified |
| `wws_card.py` | tickets and PRs worth a second look; hard CONFLICTS (both sides, with dates); NOTES (soft signals that never change the verdict); the verdict; the text |
| `wws_gate.py` | the backstop: a reply that states a ticket status, or says something is published / merged / deployed / live, with no card for that subject in the session, is sent back once |
| `where-we-stand.py` | the joint: builds the read-only SQL, parses MCP replies into evidence, dispatches commands |
| `wws_moot.py` | is a decision the newest comment still calls open about something production says is over? The ONE function behind the card's `decision_moot` receipt, the status generator's "Waiting on the operator" block and the NEEDS YOU guard (LC-1907) |
| `wws_needs_you.py` | the NEEDS YOU guard (LC-1907): a reply that opens with `> **NEEDS YOU:**` and puts a ticket to the operator as a pending decision needs a card from this turn; if that card's `decision_moot` BLOCKed the ticket, the reply is blocked with the evidence |
| `wws_t2_order.py` | T2 order (LCH-663): a reply that opens with `> **NEEDS YOU:**` and asks for the bbm-approver (T2) approval on a PR is held until every OTHER required check (the main ruleset's contexts minus `t2-human-approval` and `merge-train`) is green on that PR's head; red, running, unreported or unread (NOT CHECKED) all hold it. Reads `pull_request_read` get_status + get_check_runs, runs even while the database lookup is broken, shares the NEEDS YOU block counter (3 per session). Why: an approval counts only on its own head, so an early ask was voided by the fix push (LC-1934 · PR #3214 cost two approvals, 2026-11-12) |
| `wws_regression.py` | replays the three historical cases from `tests/fixtures/` (real evidence, captured 2026-10-22) and fails if the card stops saying what each case needs |

`decision_moot` (LC-1907). Why: a ruling raised 2026-10-10 on LC-1755 was put to the operator as open on 2026-10-23 although the article had been
live since 2026-10-21; the card read the newest comment right and nothing compared the decision with the production state it was about. The
test: an open-decision sentence in the newest comment (`wws_moot.OPEN`, and not also `SETTLED`); RAISED = the oldest comment carrying the same
quoted subject (a STATE comment that copies the item forward must not reset the clock); the runs and slugs named there or in the opening comment,
plus every run whose `jira_keys` holds the ticket; MOOT when one of those runs is done / abandoned, or its article was published, after RAISED.
Cost: one more `execute_sql` per card, and only when some newest comment holds an open decision (the last page of 100 comments is reduced to a small
profile; a longer thread may hide the opening comment, and then the clock starts at the newest). The
receipt is PASS (nothing moot; OPEN items listed), BLOCK (the card prints a CONFLICT) or NOT CHECKED (production unread). The NEEDS YOU guard
lives in this mod, not in a mod of its own, because the card ledger it reads is private to this plugin's store; it blocks a moot ask again on
the re-send, at most 3 times a session.

Ways in: a recognised trigger (once per topic, three per session, nothing for a topic the session already read in the knowledge tables);
the session's own ticket from its branch name at session start; the `lookup` tool (`mcp__where-we-stand__lookup`), on demand and not capped;
the gate's block message names that tool and the exact arguments (tickets, terms and, since LCH-554, `prs`: a PR-only claim such as "#2065 merged" is
answered by `{"prs": [2065]}`, which reads those PRs from GitHub alone and records them so the gate counts them covered).
Review by 2027-02-23: the gate's block message must only ask for a lookup the tool accepts (LCH-554); the round-trip test in `where-we-stand.py --selftest` pins it.
Review by 2027-02-23: a health issue claim is covered by reading the issue (LCH-794, operator decision 2026-11-23). `wws_gate.py` reads `bbm-health-issues#N` and the github.com issue URL as a status subject of its own; the gate never asks the lookup for it. The claim is covered only by an `issue_read` of that issue number in repo `bbm-health-issues` in this session, and the block message names that GitHub read.
Review by 2027-03-10: a same-turn read of the PR is a read of the source (LC-2067, 2026-12-10). `wws_gate.py` counts a `pull_request_read` of PR `#N` made after the last user prompt, with a non-empty result, as covering a claim about `#N` in any repo, so a status reply about a non-BBM repository (which has no card the lookup can build) is no longer blocked after a live read. A PR claim with no read this turn, a read of another number, an earlier-turn read, or an empty result still blocks; a Jira key in the same reply is not covered by a PR read.

What a card never does: summarise (every line is a raw read: a comment quoted verbatim with gaps marked `[...]`, `merged=true head_sha=...`,
the last-published timestamp, a cron schedule), pick a side in a conflict (production wins ties, CLAUDE.md section 6, and the card says so),
or call something verified from a document. Every fact carries its date and is flagged `STALE` past 14 days.

Known limits (measured on the three real cases, not guessed):
- The GitHub connector's `pull_request_read` returns `head.sha` and no `merge_commit_sha`, so a PR line shows `head_sha=` (labelled), not the merge commit.
- Branch protection (the live required-check set) is not readable through any connector the lookup uses, so a "required check" question stays NOT CHECKED on production.
- Relevance is lexical: a ticket that is the `source_id` of a high-scoring memory, or a PR cited near a topic term, can be tangential (LC-1659 on case c, PR #1126 on case b). It is shown with its title and date so a reader can discard it; it is never counted as proof of the claim.
- A memory that contradicts production in words the date patterns do not cover is not detected as a conflict (it still appears under KNOW, dated and flagged STALE).
- The gate reads sentences, not meaning: a status claim phrased without a ticket key, `#n` or a three-word slug is not seen.

### ci-preflight (LC-1846)

Why: CI runs ~19 checks per push on a CPU-bound VPS; on 2026-10-19 schema-drift-check failed twice (#1833, #1834)
and each failure cost a full round, though the check takes seconds locally.

- **`scripts/ci/preflight.sh [repo_root] [base_ref] [pr_body_file]`** also runs by hand. It diffs HEAD against the merge base and runs only the
  checks the changed files call for: **schema-drift** (added/renamed migrations; the exact guardrails G4 `extract` / grep / `judge`
  logic, using `scripts/ci/vendor/schema_drift.py` from bbm-guardrails `1b01cd8`, which must be re-copied when guardrails changes it),
  **operations-portal** (retired by LC-2828: the portal moved to bbm-web-apps, whose CI runs its checks), and (LCH-622) **the `quick` list**:
  `scripts/quick_checks.py plan` / `run ID` are called, so the checks are the ones in `scripts/ci/quick_checks.json` (file-size ratchet, owner_name,
  action pins + runner_lane + schedule_lint + sha_pins, workflow environment/permissions, cadence drift, supabase_rules, function_grants,
  table_domains), each only when its paths changed: one definition, no second list to keep in sync (the old `migrations` / `workflows` tokens are
  aliases of it). Also **floor** (`floor_presence.sh check`, needs bbm-guardrails `mutation_gate.py`: `$PREFLIGHT_GUARDRAILS_DIR`, `../bbm-guardrails`,
  `~/bbm-guardrails`, else fetched at the SHA pinned in `quick.yml` with an authenticated `gh`; absent = NOT CHECKED) and **diffsize** (WARN at 500 KB of
  diff against the independent reviewer's 600 KB limit; advisory). A failing check prints the exact accepted shape (the schema-drift waiver, the
  `size-exception:` line, the SHA-pin form, the floor_write command), and a PR-body line that looks like a waiver but would not be accepted is named.
  LCH-622 (2026-11-13) added: refuse a branch behind main's CI files, fetch the mutation gate at its pinned SHA with plain git (works in cloud sessions), run the short `tests` jobs the diff selects (`scripts/ci/preflight_tests.py`, data in `preflight_tests.json`, 90 s box), and the migration-filename check (name shape, flat directory, real date, unique version, no clash with a version already on main; ordering is not checked). `PREFLIGHT_SKIP=1` is the only skip variable the mod honours; a branch behind main only gets a WARN. Full run measured at 34 to 35 s warm on a diff that selects the whole `tests` harness (the `tests` section is 17 s of that; a typical diff takes a few seconds; 180 s box). A job whose Python module is missing in the container is NOT CHECKED with the module name, not a FAIL. Kill switch: delete the check from `scripts/ci/preflight.sh`, or `PREFLIGHT_SKIP=1`.
  bbm-guardrails has its own `scripts/ci/preflight.sh` (its `fast-checks` list + file-size ratchet, ~70 s); this mod runs it the same way.
  Exit `0` all pass, `1` any FAIL, `2` nothing failed but something is NOT CHECKED (never counted as a pass).
  Known differences from CI: PR-body "by design" overrides are seen only when a body file is given (the push hook passes the open
  PR's body, below (LC-1953: with NO body in hand, a schema-drift failure that is only a missing reader/writer, which a body declaration would satisfy, is reported NOT CHECKED with the how-to instead of blocking, and CI still judges it; a body that was read and lacks the waiver, an `updated_at` failure and an extract error still FAIL); by hand, the third argument or `PREFLIGHT_PR_BODY_FILE`); CI checks the PR
  merge ref and this reads HEAD (a branch behind main can fail here and pass there). Parity measured at `abee088f`
  (LC-1836 actions tab): the same 13 columns fail locally as in CI run 39309354157.
- **Push hook** (`tool.call` on Bash): a `git push` (also `git -C dir push`, `cd dir && git push`, inside `bash -c`) runs the script
  in that repo (180 s time-box). Exit 1 denies the push with the failing summary (about 40 lines) and the bypass; exit 2 allows with a
  NOT CHECKED warning; a timeout or crash allows with a NOT CHECKED warning; 0 allows quietly. `--dry-run`, `--delete` and
  `git push origin :branch` are not pushes. Matching is on parsed commands, so `echo "git push"` and a commit message naming a push
  do not match; `$(...)`, aliases and scripts that push are not seen (fails open). A repo without `scripts/ci/preflight.sh` is left alone.
  **PR body (LCH-582):** before running, the hook looks up the branch's one open PR through the GitHub connector (`github`, then
  `GitHub_Custom`), writes its body to `<git dir>/ci-preflight-pr-body.md` and passes it as the third argument, so a column declared
  "read-only/write-only by design" in the PR body passes locally as it does in CI. No PR, two PRs, no remote or a connector failure
  runs the script without a body, as before. A deny says that nothing in the command ran, so a chained `git commit ... && git push`
  did not commit either.
  **Bypass for a real emergency:** put `PREFLIGHT_SKIP=1` in the command; the push is allowed with a note.
- **Update-branch guard** (`update_pull_request_branch` on the `github` and `GitHub_Custom` servers): reads the PR's check runs and
  denies while any is failing or still queued/in progress. It still ALLOWS updating a green PR, although CLAUDE.md section 5 says
  never click Update branch: do not. Advisory-strength: if the check runs cannot be read (or none exist yet) it ALLOWS with a warning.
- **Batching nudge:** a second successful push to the same branch within 10 minutes adds a warning. Warning only.

Tests: `claude plugin test claude-mods/ci-preflight` (decision logic and hooks) and `bash scripts/ci/preflight.selftest.sh` (the script,
against a throwaway git repo; run by the `claude-mods--mods` job in `tests.yml`).

### t2-evidence-fill (LC-2156)

Why: LC-2153 has the operator approve T2 PRs (money and config) from a `## Evidence` section instead of the diff, and its
step 3 says the section must cost the operator nothing. This mod is the session side: the session that opens the PR fills it.

- **Capture** (`tool.call` on Bash, after the command): a successful test run (selftest, `mutate.py`, `preflight.sh`, pytest,
  `claude plugin test`) leaves its last count line, number-first (`killed 31` becomes `31 killed`, `cases=12` becomes `12 cases`,
  the shape the judge's `counts` rule accepts). The newest per script are kept for six hours in the mod's store.
- **Fill** (`create_pull_request` / `update_pull_request` on `github` and `GitHub_Custom`): only when the session has a checkout of
  the PR's repo carrying `scripts/ci/t2_evidence.py`, so every other repo is untouched. The tier is computed from the head branch
  against `origin/main` with `scripts/ci/tier_label.py`; a tier other than T2 is left alone, an unreadable one is filled but never
  refused. It inserts `t2_evidence.py template` after "What this PR does" when the section is missing, writes the captured counts
  into the empty `counts` slot (never over the session's own words), checks the result with `t2_evidence.py body --file`, sends
  the call with the rewritten body and tells the model which slots are still empty.
- **Refuse**: a call that would make a T2 PR ready for review (create without `draft: true`, or `draft: false` on a draft) while a
  slot is still empty is refused with the gaps and how to fill each. `n/a: <reason>` always satisfies a slot, so it cannot trap a
  session. A body edit on a draft is never refused.
- **PRs opened with `gh api` (bbm-work#3159)** (`subscribe_pr_activity`, after the call): project threads have no GitHub connector,
  so the two rules above never saw their PRs. Every session subscribes to a PR right after it opens one; at that moment the mod
  reads the PR from GitHub (`gh api`), judges the real body the same way and tells the model which slots are empty, with the
  section it could fill to paste. It never refuses: the PR exists already, and the `t2-evidence` CI check still judges it. Reading
  the shell command before it runs was rejected: the body, branch and repository usually sit in variables or files the same
  command writes, so a refusal there would be a guess.
- **Bound to the PR (LC-2310):** a captured run is stamped with the branch (empty when detached), HEAD sha and whether the tree
  was dirty (`cd <dir> &&` prefix, else the event's cwd, else the hook's). Fill uses a run only when it ran on the PR's head branch
  (or on no known branch) AND its commit is the PR head or an ancestor of it (test, then commit: one behind is normal; dirty or
  clean; a run not at the head is marked `[run at <sha>]`). Runs from another branch, from a commit outside the head's history, or
  unstamped are left out, the Tests slot stays empty, and the model is told `NOT CHECKED` with each reason. A hand-written Tests
  line is never overwritten. Back-out: revert the PR (runs return to session-scoped). Review by 2027-02-23: the operator
  approves T2 from this section, so it must never carry results that do not test the PR's own diff.
- Slots, headings and rules are data in `scripts/ci/t2_evidence.json`, read at run time; nothing is copied here.
- Logic: `hooks/t2-evidence-fill.py` (`--selftest`, mutation floor shard). Plumbing: `tests/*.test.ts`. Fails open on any error.
  Kill switch: `claude plugin disable t2-evidence-fill`, or drop it from `CLAUDE_CODE_PLUGIN_DIRS`.
- Project threads load it through the account-level marketplace since 2026-11-17 (LC-2200); the PR template's section and
  the `github-architecture` skill line stay as the fallback.

### Receipt guard: plain commands (run-state, LC-1711 / LC-1735 / LC-1736)

Receipt code and its tests name the writer scripts constantly, so these are exempt from the guard: a
`--help` / `-h` / `--dry-run` / `--selftest` run of the writer itself, a segment whose first word is `echo`,
`printf`, `cat` or `tee` (it only prints or writes text), and the body of a **quoted-terminator** heredoc
(`<<'EOF'`, `<<"EOF"`) that `cat`/`tee` writes to a file. There is no shell parser to get wrong: **an
exemption applies only when the whole command is plain AND the segment's first word is on that allow-list**
(the writer, or echo / printf / cat / tee; `perl -e ... -- --help` is judged). A command that is not plain is
judged exactly as if no exemption existed, and **plain fails closed on every character the code does not
model.** The text outside a cat/tee quoted-terminator heredoc body is not plain if it contains any of:
`#`, `\`, `${`, `$'`, `$"`, a backtick, `$(`, `>(`, `<(`, a single `|`, a single `&`, an unclosed quote, a heredoc that
was not dropped, `eval` / `source` / `alias` / `function` / `name()` / a leading `.` / a `PATH=` assignment, or
`bash sh zsh python python3 node` with `-c`, `-` or a `<` after it. A command with a comment or a backslash simply
gets no exemption (a few false positives are the price; comment text is judged like any other text). A
`# Title`, a backslash or a backtick INSIDE a dropped body is just data. Redirect targets are not flags
(`W 2> --dry-run` is judged). An unquoted-terminator heredoc body is never dropped (it expands `$(...)`). A real
invocation, however chained with `&&`, `;` or a newline, is always judged.

**All-or-nothing (LC-1736).** Text written to a FILE (a cat/tee heredoc body, an `echo`/`printf` redirect) is data only
if nothing later runs that file, and the ways to run a file (`sh f`, `./f`, `timeout 5 sh f`, `( sh f )`,
`if true; then sh f; fi`, `x="sh f"; $x`, `python3 p.py`) cannot be listed. So the command is exempt only when it is
plain AND **every step** is one of: print-only `echo`/`printf`/`cat` (no `>`, no heredoc); a file write by cat/tee/echo/
printf whose TARGET is not risky (a `.git` path component, `.gitconfig`/`.gitattributes`/`.gitmodules`, `.config/git`, a `$`, or
a glob or quote in the path: a hook or config written there is run by a later `git status`; `.gitignore`, `.gitkeep` and
`.github/` are ordinary files; only the target is checked, never the text written);
the writer's own `--help` / `--dry-run` / `--selftest`; `git add|status|diff`, `ls`, `grep`, `wc`,
`claude plugin test|validate` (mirrors refresh-run-guard), and (LC-1739, cut to the minimum after nine review rounds
showed every extra form of parsing drew a new finding) two EXACT forms:
`git commit -m '<single-quoted text>'` or `-m <one word of [A-Za-z0-9._:-]>`, optionally `-a`/`-am`,
nothing after it (a double-quoted message, `-F`, `--amend` are judged); `mkdir -p <path>` with a path of
`[A-Za-z0-9._/-]` and no `.git` component. `cd` is out: a write after it has an unknown real directory, so a target like
`config` could be `~/.config/git/config`. `git log`, `head`, `tail`, `sed`, `test`, `[`, `chmod`, `mv`, `git push`, `gh`,
`bun`/`npm test` and `make` stay out and ask, as on main: they run or edit files. `--output` / `--chmod` anywhere in a
step, and an unquoted `` $ ` | ; & < > ( ) { } \ `` in a prefix-form step, remove the exemption. A write target named
like any git hook or inside a `hooks` dir is risky (`core.hooksPath` can point anywhere and `git commit` is
allow-listed); a target with `( ) < >` is a process substitution. Any other step and the WHOLE command is judged,
bodies and payloads included. This closes the old known limit (`cat > run.sh <<'EOF' ... EOF` then `bash run.sh`).

refresh-run-guard uses the same test (LC-1734) so a `cat > test.ts <<'EOF'` that only QUOTES the Webflow
publish URL is not denied as a publish. It carries a copy (`refresh-run-guard/hooks/plain.ts`, a mod cannot import
a sibling); `ci_gates.py parity` fails CI if the block between the `PLAIN-COMMAND` markers differs from
run-state's. Only that block is shared: run-state's risky-target rule and step allow-list exist in run-state only. There the dropped body is kept (judged) unless **every other step** of the command is on an allow-list:
a cat/tee quoted-terminator heredoc write, `git add|status|diff`, `ls`, `grep`, `wc`, `claude plugin test|validate`.
The file a heredoc wrote can be run in more ways than any deny-list names (`timeout 5 sh f`, `if true; then sh f; fi`,
`{ sh f; }`, `npm run p`, a hook behind `git commit`), so anything else keeps the bodies judged. A cat/tee target that contains `.git` (a hook, `.git/config`, `.gitattributes`: a later `git status|add|diff` can
run what was written there) or a `$` also keeps the body judged. Without the exemption, refresh-run-guard judges
BOTH the raw command and the command with every heredoc body cut out and denies if either does (an apostrophe in a
body can pair with a later quote and hide a call in the raw view; the cut view has no body to pair with). Its
splitter keeps the outside-quotes backslash skip, so `'don'\\''t'` and `don\\'t` do not open a quote. When a non-plain
command has a `#`, refresh-run-guard judges it twice (as written, and with comments cut off) and denies if either
says publish: the splitter reads the apostrophe in `# it's` as a quote that can hide a later call, while cutting
comments can itself hide code (`` echo `echo a # b`; curl ... ``). Its splitter also understands `$'...'`. Edit / Write /
NotebookEdit never reach refresh-run-guard (it hooks Bash, SQL and the Webflow tools only), so a file whose content
quotes the URL was never denied by it; a test pins that.

**Unquoted heredoc bodies (run-state only, LC-1732).** A cat/tee heredoc with an UNQUOTED terminator (`cat > plugin.json <<EOF`)
is treated as data too when its body has no `$(`, backtick or backslash, nothing before the operator on its line is a quote
or other shell syntax, and every earlier line's quotes are closed: `run-state` rewrites the operator to its quoted form
before the plain test (`quoteSafeHeredocs`, outside the shared PLAIN-COMMAND block, so refresh-run-guard is unchanged).
The all-or-nothing rule applies as before, so a body is still judged when any other step is not on the allow-list.
Reason: a scaffolding heredoc that only DESCRIBED `refresh_runs` or the receipt writers made a child session with no
Supabase MCP ask a question nobody could answer. Review by 2027-02-23: this exemption exists so documentation text is not
mistaken for a receipt write.

**Read-only commands over the writer (run-state only, LC-1932 part 2).** A step that merely reads a file naming the writer
(`grep -n def .../write_stage_receipt.py`, `sed -n '1,80p' ...`) is not a receipt write (`isReadOnlyStep`). Every `|` stage must be
grep / egrep / fgrep / rg (no `--pre`) / head / tail / wc / ls / cat / nl / file / stat, `sed -n` with a plain line range, or
`git log|show|diff|blame|status|ls-files`, with no `--output`, `--ext-diff` or `--textconv`; after quoted text is blanked the step may hold
no `# $ backtick ; & < > ( ) { } \` (only `2>&1` and `2>/dev/null` pass). LC-1932 part 3: inside double quotes a backslash before anything but `"`, `$` or a backtick is regex syntax (`\|`, `\.`, `\(`) and is blanked with the quote; `\"` / `\$` / `\`` and an unclosed quote still show the backslash and are judged. Anything else is judged. The writer actually run, in any
chain, is still a write. Review by 2027-02-23: this rule exists so reading the writer's source in an unattended session is not
mistaken for running it. Not changed: with no readable plan a real write still asks and, with nobody to answer, is refused.

**Link-only edit of a barrier (run-state only, LC-2244).** Repointing the packet link the Refresh progress tracker shows is not a
state change, and in a project thread nobody can answer a confirm, so the ask was a refusal and the tracker kept a stale link.
`isLinkOnlyEdit` lets through exactly one statement shape and judges everything else as before: `UPDATE refresh_run_sections SET
human_action = jsonb_set(human_action | coalesce(human_action,'{}'), '{requested,artifact_url}', <one http(s) URL literal>[, true])
[, updated_at = now()] WHERE <id = uuid> | <run_id = uuid AND section_key = 'key'> [RETURNING cols]`. Any other column (status,
findings, started_at, completed_at), any other json path, `||`, `#-`, a whole-object replace, a non-URL or computed value, a WHERE
that does not pin one row (or has `or`, `in`, a subquery) is not link-only; so a second statement in the same call is judged on its
own. The edit needs no readable plan, since it carries no receipt. Review by 2027-02-23: this exemption exists so the operator's
tracker never keeps a stale packet link because a confirm had nobody to answer it.

### draft-session (LC-1714)

Pin a session to a run: `/draft-start <run_id> <article_id> <slug> [v1|v2|standard]` (first three required), or set the
userConfig fields. The template matters because the lint receipt does not say whether the V2 method rules applied:
an unstated or unknown template is treated as v2, so the receipt stays locked unless those rules ran. Then:

- **Contract:** `stages/v2_s6_draft.md` is read from `contractPath` (default
  `/home/user/bbm-refresh-agent/stages/v2_s6_draft.md`) on every prompt compose. Unreadable = a loud
  "do not draft" section, and `/draft-done` refuses.
- **`/draft-done [plan.json]`:** runs `draft_lint.py` from `$BBM_INFRA_PATH` (else the session root; never the
  cwd) with `--run-id`, `--pre-receipt` (LC-1869: skips ONLY the "v2_s6 status is not done" finding, since that status is the outcome this lint decides; recorded as `counts.checks_scoped`, and the mod refuses a receipt whose `checks_scoped` is anything but exactly `["draft_receipt_complete.status"]`) and `--output`, then reads the lint's own receipt. Exit 0 AND a receipt that says the
  locked-heading rule ran (and, for a V2 plan, the approved-method rules) unlocks the Draft receipt. A PASS that
  skipped a check prints "PARTIAL LINT, receipt stays locked". A plan for another article never unlocks.
  Because `--run-id` is passed, the lint needs Supabase creds; a cloud session without them gets exit 2 and
  stays locked (by design: no creds, no proof). **Since LC-1869 such a session is not run locally at all:** with no
  `SUPABASE_SERVICE_ROLE_KEY`, `/draft-done` runs nothing and prints the CI dispatch (below).
- **Receipt gate:** blocks `write_stage_receipt.py` for stage 6 (missing or garbled `--stage` counts), and any
  write to `refresh_run_sections` / `refresh_runs` that mentions `status` unless it only carries not-passing
  words. Default-deny, so a findings write that also says "done" is gated too.
- **Re-lock:** a draft writer CLI, a write to an article table, an edit to one of this article's files, or an
  edit to the linted plan file. Scratch and notes edits do not.
- **Pins:** receipts and writer CLIs must name this run (`--run-id`); article-table SQL needs a bound
  `article_id = '<pin>'`; run-table SQL a bound `run_id`; article files (any depth under `bbm-content/` or
  `articles/`) must match the slug exactly, and with no slug every article file is refused.
- **A gate that throws before reaching the tool denies** (after the tool ran, the catch handler reports the real outcome).

#### Cloud drafting path (LC-1869)

A session an orchestrator spawns cannot type `/draft-start` and never holds the service role. Two additions, neither of which
lets a session produce a passing stage-6 receipt:

- **`draft_pin {run_id, article_id, slug?}`** (tool `mcp__draft-session__draft_pin`): validates uuid shapes and sets the same
  state `/draft-start` sets. A pin only ADDS restrictions (an unpinned session is not gated), so setting one is safe. The same
  run again is a no-op (it does not re-lock a lint pass); a different run, or the same run with a different article/slug, is
  **refused**; a slug may be added to a pin that has none. There is no unpin and no template argument (the template is only
  ever read from userConfig, so a model cannot ask for the looser v1 reading). Optional: set `BBM_DRAFT_RUN_ID` and
  `BBM_DRAFT_ARTICLE_ID` in the session environment and the pin is taken at session start (both must be uuids, else nothing is
  pinned and a toast says so). While pinned, a `run-refresh-stage-gate.yml` dispatch must name the pinned `run_id`.
- **No service role = CI lint.** `/draft-done`, and the tool **`draft_lint_request`**, do not run the lint when
  `SUPABASE_SERVICE_ROLE_KEY` is absent. They return the exact dispatch (`mcp__github__actions_run_trigger`,
  `run_workflow`, `run-refresh-stage-gate.yml`, `inputs {run_id, gate: stage-6-draft, dry_run: "false"}`) and change nothing:
  the receipt stays blocked, and `draft_lint_request` re-locks any earlier pass. The `stage-6-draft` gate
  (`webflow/bulk-operations/refresh-stage-gate/gate_runner.py`) runs `draft_lint.py --article-id --run-id` with credentials and
  writes the stage-6 receipt from the real result.

Hardening (LC-1869 security review):

- **Orchestrated sessions MUST set `BBM_DRAFT_RUN_ID` and `BBM_DRAFT_ARTICLE_ID`.** A tool pin lives in memory and is lost when the
  mod reloads; the env pin is not. While the env var is set, `draft_pin` refuses any other run/article even with no in-memory pin.
- **Once pinned, every `actions_run_trigger` call is held to one shape:** method `run_workflow`, owner/repo exactly
  `brand-bridge-media/bbm-infrastructure`, `ref` exactly `main`, `workflow_id` exactly `run-refresh-stage-gate.yml` (a numeric id or any
  other workflow is denied), `inputs.gate` exactly `stage-6-draft`, `inputs.run_id` the pinned run. The ref rule matters: the workflow
  runs with the service role, so a branch's edited `draft_lint.py` / `gate_runner.py` would run with it. Other methods (rerun, cancel)
  are denied too.
- **Shell routes are denied too.** While pinned, Bash is refused for `gh workflow ...`, `gh run ...`, `gh api ...` (leading flags,
  quoting and extra whitespace tolerated, case-insensitive; `GH_TOKEN=x gh ...` and `bash -c "gh ..."` wrappers included) and for any
  `curl` / `wget` / `http` call to `api.github.com` whose path reaches `dispatches`, `actions/workflows` or `actions/runs`. Not seen: a
  script or another HTTP client that builds the request elsewhere.
- **The dispatch and shell guards fall back to the env pin** when the in-memory pin is null, so a mod reload does not lift them
  (both env vars must be uuids).
- **These mod guards are defence in depth.** A mod only governs the session it is loaded in. The structural control is LC-1874 (the
  service-role key held in a GitHub Environment restricted to `main`), which makes a branch's copy of the lint unable to read the key
  whatever a session does.
- A findings-race loss (the `v2_s6` findings kept changing while CI built the merge) exits 1 and writes nothing; the recovery is to
  re-dispatch once the session has stopped writing.
- The local lint receipt is written under a directory `mktemp -d` creates for that call (no predictable `/tmp` name); no directory = no
  lint. In CI, `gate_runner` deletes the previous lint receipt file before running the lint.
- `gate_runner` re-reads the `v2_s6` findings right before writing and rebuilds if they changed (the writer replaces the whole column);
  if they never settle it writes nothing and fails.
- **`findings.draft_lint_ci` is advisory evidence only.** The session can write that key (it can write any `v2_s6` finding), so it must
  NEVER be used as a gate input. The authoritative record is the stage-6 entry in `refresh_runs.stages` that CI writes. `lint_sha` is a
  hash of the lint RESULT (used only to recognise a repeat), not a signature; gate 6.5 re-lints from scratch and does not read it.

Who writes what: the **session** posts its findings to `refresh_run_sections` (`v2_s6`: `article_content`, `product_copy`, ...)
through the Supabase MCP, BEFORE dispatching (the lint reads them). **CI** writes the stage-6 `refresh_runs.stages` entry and
the `v2_s6` section status (`done` only on exit 0 AND a lint receipt that says passed, heading rule ran and, where the run
needs it, the V2 method rules ran; `fail` with the lint's reasons on exit 1; nothing at all, exit 1, when the lint could not
examine the draft), and adds one key, `findings.draft_lint_ci`, to the findings the session posted (the others are carried
over and read back). Re-running on an unchanged result writes nothing (`lint_sha` in the receipt note). `dry_run` defaults to
true. The session then reads the receipt back (read only).

Not covered: a stage-gate dispatch by numeric workflow id (the `run_id` pin is judged only when `workflow_id` names `run-refresh-stage-gate`); Webflow MCP CMS writes; shell writes built from variables/globs/`python -c` (the Bash file check is
best-effort: cp/mv/install/rsync/ln/tee/sed -i/redirects naming an article file); the interpreter is `python3` from
PATH (draft_lint_tool.py uses its own `sys.executable`).

### Idle timers and stale wakes (LC-2043)

Measured 2026-11-03 (`claude 2.1.317`, headless stream-json session, a probe mod with `$.clock.every(5000)` and a timer-driven
`$.prompt.submit`, 55 s idle between turns): timers kept firing every 5 s while idle and a submit from a timer started a new turn.
So in a local session neither "the timer does not fire" nor "the submit waits for the next turn" holds. The 2026-11-03 incident
(no fleet-tracker wake for ~1h40m, three delivered together once the operator typed) is therefore not reproducible in a local
process and is **NOT CHECKED** for the cloud container; the mods are designed for the worst case, that neither timer nor submit
runs while the session idles, which is what `idle-backstop-guard` enforces. Probe constraints worth knowing: a hooks module may import
nothing but `claude-code` (no `node:fs`), `$` may only be passed to functions declared in the module's own file, and log output
goes through `$.ui.log(..., { to: 'debug' })`.

`fleet-tracker`, `pr-ci-watch`, `workflow-run-watch` and `dispatch-watch` now stamp each wake at delivery. A wake that arrives 5+ min
after its event reads `... (event at 21:21Z, delivered 97 min late)` (with the date when 12+ h old). The event time is the real one
where the source says it: a run's `updated_at`, a PR's `merged_at`, a check run's `completed_at`, the child's own `updated_at`; for
time-driven wakes (no run appeared, still running, stuck queue) it is when the threshold was crossed. The helper block between
`LATE-NOTE-BEGIN` and `LATE-NOTE-END` is copied into each mod's `logic.ts` (a mod cannot import a sibling) and tested in each.

## Callout convention (LC-1711)

A mod that **denies, asks, blocks or changes something** must make it visible twice:

1. **Prefix** the reason / message text with `[mod:<name>]`. That text reaches the model in the
   tool result (a `{ deny }` string, a `tool.check` reason, a tool's `result`, a command's `text`),
   so the model can say which mod acted. `CLAUDE.md` §5 (Conventions) tells it to; this section is the rule's owner.
2. **Toast** the same text with `$.ui.toast(...)`, so the operator sees it. A toast alone never reaches the
   model ("it leaves the transcript and the model untouched"), which is why both are needed.

Each mod has one small `say($, reason)` helper (module-level function: the engine follows `$` only into
top-level functions, so it cannot be a closure inside `register`) that does both and returns the
prefixed text. A deny site reads `return { deny: say($, 'why') }`.

Informational surfaces (bands, status lines, panes, the fleet dashboard) need no toast. Routine events
stay silent: a fleet-tracker wake-up turn and a plain `note` are prefixed but not toasted (one toast per
REVIEW_READY or per note would be noise); a `needs_you` flag and a refused note do toast.

Each mod's `tests/callout.test.ts` asserts the prefix **and** the toast on a deny / ask path (and that
an allowed call carries neither). Each was mutation-checked: removing the prefix, or the toast, fails it.

### Mod actions log (session-close)

`$.store` is private to one plugin, so mods cannot share a log. `session-close` instead derives it from
what it can see: the deny / result / context text of every tool call that reaches its hook, and every
toast any plugin fires (`on('ui.toast')`), matching a string that *starts* with `[mod:<name>] <reason>`
(`[mod:` quoted mid-text in a diff or file is ignored, and only the results of `unwatched-job-guard`'s and `price-freshness`'s own tools are scanned; for every other tool, including MCP file and
search tools, only the `deny` / `context` a mod attaches counts). A toast cut at 160 characters (`...`) and its full deny line are one entry. `/close-out` and the
wrap-up nudge print `Mod actions this session: [name: reason] ...` (newest last, 30 kept, its own
nudges excluded). It is a floor, not a census: an action that never reaches its hook is not listed.

## Loading a mod: measurements

Install from the `bbm-mods` mirror, never from this repo (see "Sessions in OTHER repos").

### How a fresh cloud session loads it (measured 2026-10-07, claude 2.1.292)

| Approach | Result |
| --- | --- |
| `enabledPlugins` + `extraKnownMarketplaces` in a project `.claude/settings.json`, fresh headless session | **Did not load.** Debug log: `Skipping orphaned enabledPlugins entry ...: marketplace not registered`. Declarative settings do not register the marketplace in a headless run. (Interactive trust-prompt path not tested.) |
| `claude plugin marketplace add <owner>/<repo>[@ref]` + `claude plugin install <mod>@bbm-mods --scope user`, then start a session | **Loaded.** Hooks module `fleet-tracker@bbm-mods` loaded, `/fleet` registered. Whole add+install took ~5 s; re-running is idempotent ("already installed"). |
| `claude plugin install ... --scope project` | Works, but **edits the committed `.claude/settings.json`** (`enabledPlugins`). Do not run this in the repo; it would enable the mod for every session. |

A `claude plugin install ... --scope user` applies to the next session start; an interactive session also activates
it immediately with no reload.

### Enabling the mods in cloud sessions (LC-1711, measured 2026-10-08, claude 2.1.294)

A committed `enabledPlugins` / project `env` does **not** load the mods in a fresh headless or cloud
session (project settings wait for a trust dialog a cloud session never shows; headless run logged
`Ignoring ... permissions.allow entries ... workspace has not been trusted`). What loads them is an
**environment variable set on the cloud environment** (environment settings, not the repo):

```
CLAUDE_CODE_PLUGIN_DIRS=/home/user/bbm-infrastructure/claude-mods/fleet-tracker:/home/user/bbm-infrastructure/claude-mods/draft-session:/home/user/bbm-infrastructure/claude-mods/run-state:/home/user/bbm-infrastructure/claude-mods/session-close:/home/user/bbm-infrastructure/claude-mods/refresh-run-guard:/home/user/bbm-infrastructure/claude-mods/pillar-brief-guard
```

- Absolute paths only: relative paths and `$CLAUDE_PROJECT_DIR` are not expanded (0 mods loaded).
- A session only gets the mods when **bbm-infrastructure is one of its repos** (the path must exist).
  A missing directory is skipped: the CLI starts, loads the rest, and writes one `WARN ... Plugin path
  does not exist ... skipping` to the debug log only. Nothing is shown to the user, so a session
  without the checkout simply runs with no mod guards (run-state's receipt guard included).
- With this variable AND the marketplace install both present nothing loads twice: the debug log says
  `Plugin "<mod>" from --plugin-dir overrides installed version`. The declarative marketplace entries
  stay useful for interactive sessions only.

### Sessions in OTHER repos (LC-1729)

`CLAUDE_CODE_PLUGIN_DIRS` only reaches sessions that have bbm-infrastructure checked out. For a mod
every BBM session should run whatever its repo (fleet-tracker), install it at user scope from the
environment's **setup script**, the path measured to load above:

```
{
  claude plugin marketplace add brand-bridge-media/bbm-mods; echo "rc_marketplace_add=$?"
  claude plugin install fleet-tracker@bbm-mods --scope user; echo "rc_fleet_tracker=$?"
  claude plugin list
} >> "$HOME/.bbm-mods-setup.log" 2>&1 || true
```

**Install from the public mirror, never from this repo (LC-1729, measured 2026-10-19).** The
setup script runs before the session has GitHub credentials, so cloning this private repo fails
(`could not read Username for 'https://github.com'`), with or without the repo attached to the
session. `brand-bridge-media/bbm-mods` is a public snapshot of `.claude-plugin/` + `claude-mods/`
that `.github/workflows/mirror-claude-mods.yml` overwrites on every merge touching a mod (tracked
files only, no history, secret-scanned by `.github/scripts/build_bbm_mods_mirror.sh`, fails closed).
Edit mods HERE; edits in the mirror are lost on the next sync. A PR on the mirror from anyone but
the owner is closed automatically and @mentions the operator (`.github/mirror/bbm-mods/`). The log file is
how a session checks the install ran: `cat ~/.bbm-mods-setup.log`.

fleet-tracker belongs on that list (LC-1834): orchestrators run from other repos too, and a
child session the mod is not loaded in is never watched. The setup script is per cloud
environment, so every repo that environment serves gets the mods; a second environment
needs the same lines. Installed mods track the mirror's `main` (this repo's `main` as of the last sync) at container start.

With both present nothing loads twice (the plugin-dir copy overrides the installed one).

## Test

```
claude plugin validate .                     # marketplace manifest
claude plugin validate claude-mods/<mod>     # manifest + what the hooks module calls
claude plugin test claude-mods/<mod>         # runs tests/*.test.ts against the engine
```

On PRs, CI is the `claude-mods--mods` job in `.github/workflows/tests.yml` (paths: `claude-mods` in
`scripts/ci/tests_suites.config.json`; `claude-mods.yml` runs only by hand). It installs the CLI from npm (pinned, ~20 s) and runs all three for
every mod. It fails on zero mods, an unlisted mod, a mod with no test, or a test run
that reports no passes. `validate` warns "gating hook without .catch" on
fleet-tracker's tool handlers; they only serve the mod's own tools, so it is left as is.
