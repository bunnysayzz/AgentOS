# Changelog

All notable changes to AgentOS are documented here.

## v0.4.86 - 2027-01-02

- Deep UI Jan 2 fixes (#549, #550, #560). Graphs header reads
  plainly ("N most recent runs across workflows, agents, teams and
  orchestrators"). Guest chat suggestions match the agent: starter
  agents carry their own try samples and the fallback picks by
  agent kind, so only support agents open with the ORD-1234 order
  question. Workflow canvas Fit View can zoom below the old 0.6
  floor (now 0.15) so wide graphs actually fit, the stock fit
  button uses the same padded, trigger-clamped fit, and zoom-out
  is no longer stuck. Sidebar nav gets bottom padding so the last
  rows scroll clear of the pinned footer, plus a fade cue while
  more rows sit below. Dashboard model count counts the ready
  providers' models (registry rows plus default models) instead
  of reading 0 while guest chat works. Guest chat receipt shows
  elapsed time like the signed-in receipt, and the quota header
  updates from the post-message counts in the terminal event.
  Guest tool count verified at 21 (10 public, 8 starter, 3 demo
  workspace); no tool was missing.

## v0.4.85 - 2027-01-01

- Guest workspace and starter pack expansion (#559): 15 agents,
  14 workflows, 22 prompts, 21 tools, 5 teams, 4 orchestrators,
  10 knowledge docs and a complete Customer Support Desk use case
  in the shared guest workspace.

## v0.4.84 - 2027-01-01

- Operator cap exemption on the hosted demo. Accounts in
  AGENTOS_OPERATOR_EMAILS and superusers skip hosted free caps
  (credit, runs, tool volume, creation counts, signup) so the
  operator can test on the demo instance. Operator spend does not
  drain the global free pool. Guest caps, normal users, approvals
  for outside writes and write-only secrets are unchanged.
  Exemption use is audited without secret values.

## v0.4.83 - 2027-01-01

- Cloudflare Workers AI env seed. Setting CLOUDFLARE_API_TOKEN plus
  CLOUDFLARE_ACCOUNT_ID seeds the cloudflare provider with the
  OpenAI-compatible base URL for that account and the Llama 3.1 8B
  default model. Token without account id seeds nothing and says so.
  An already configured provider is never overwritten, and a stored
  placeholder account URL heals from env. The demo env-key fallback
  uses the same account URL. Guest demo chat falls back to
  Workers AI when the demo agent provider is not configured on the
  deployment, instead of answering 503 at the demo gate.

## v0.4.82 - 2027-01-01

- Demo starter agents point at the demo provider (#498 follow-up).
  v0.4.81 published Writing Starter, Research Starter and Daily
  Helper, but they still named openai/gpt-4o, which the demo has
  no key for, so guest chat answered 503. Demo healing now aligns
  them to agentrouter/deepseek like the four preset agents.

## v0.4.81 - 2027-01-01

- Deep UI Jan 1 fixes (#548-#553, #498). Email Settings tab no
  longer loads forever on a fetch error: server detail plus Retry.
  Quota message names the actual next reset date (today/tomorrow,
  13:30 IST) on backend and frontend, and GraphQL context-phase
  failures keep their REST detail so list pages show the quota
  card. Sidebar reveals a half-clipped active item instead of
  leaving it under the fold. Canvas fit clamped and inspector
  pan clamped so the trigger never sits behind the palette; demo
  workflows seed/heal active instead of draft. Busy state is per
  row for team Activate, prompt promote and review annotate.
  Budget unknown rows read "Unrecorded agent/user"; tool test
  panel distinguishes no schema from no arguments. Demo starter
  agents publish so guest chat works; recent runs sort on
  normalized timestamps.

## v0.4.80 - 2027-01-01

- Batch 16 quality loops (#539), all five items. Pairwise review:
  two completed runs of the same agent side by side in the Review
  Queue, pick the better one or a tie with a note, stored as a
  preference and the pair leaves the queue. Code evaluators: per
  eval case deterministic checks (contains, exact, regex, JSON
  schema, latency and cost ceilings) with no LLM spend, shown next
  to the judge score, and a failed code check fails the case.
  Thread level online eval: a whole chat session, the completed
  runs sharing one session_id since there is no separate server
  session entity, judged as one conversation when thread scoring
  is on, sampled like online evals under the same daily budget.
  Prompt experiments: staging vs production label over one dataset
  through one agent, pass rate, average score and cost side by
  side, with one-click promote of staging after. Score analytics:
  annotation, judge, thread and pairwise trends per agent over
  time on the Review Queue page. Member+ server enforced, guest
  demo never spends.
- Dependabot: #512 typescript 7 and #482 vitest 5 still held.

## v0.4.79 - 2027-01-01

- Hosted free tier phases 2-4 (#544), demo/hosted mode only.
  Phase 1 leak fixed: caps, credits and signup now activate only
  in demo/hosted deployment mode; personal, local and server
  self-host answer 404 on hosted endpoints and stay uncapped
  whatever switches are stored. Signup with Google and email,
  verification before credits, Turnstile config, disposable and
  velocity checks, daily signup cap, waitlist. New hosted users
  get a seeded Personal workspace: 4 active agents, teams,
  orchestrators, workflows with sample inputs, prompts, knowledge,
  every builtin including send-email, starter weather, currency,
  QR and Python, Slack preview sink and an HTTP example. Guest
  approval no longer dead-pauses, public demo publishes all four
  agents including Code Reviewer. Per-tool daily volume caps,
  creation caps, send-email verified-own-first, admin suspend and
  metrics. Switches stay off and cannot turn on until persistent
  storage, email sender and Turnstile are ready.

## v0.4.78 - 2027-01-01

- Fix main e2e red (#546). TabBar scroll math used offsetLeft, which
  includes the sidebar margin, so at 768px the Settings tab strip
  scrolled on mount and the Profile tab sat under the sidebar.
  Rect-based scroll math clamped to the strip, with a regression
  test that fails on the old code.

## v0.4.77 - 2027-01-01

- Hosted free tier phase 1, operator caps core (#542). Switches for
  hosted signup, free credits, kill switch and waitlist, all off by
  default, plus global, free plan and per-user caps persisted in the
  store and editable live from Admin Settings with audit. Defaults:
  $10/month global, $1/month and $0.10/day per user, 30 runs/day,
  300/month, 1 concurrent, and volume caps for agents, teams,
  workflows, prompts, tools, knowledge, storage, members, invites,
  API keys, MCP, connectors, schedules and retention. When free
  credits are on, platform-key runs reserve per-user plus global
  inside the existing budget reservation, settle on actual spend
  and release on failure; BYOK runs bypass. Signed-in users see
  their own usage at GET /hosted/usage. With switches off, guest
  demo and existing budgets are unchanged. Signup stays closed
  until the later phases land.

## v0.4.76 - 2026-12-31

- Deep UI Dec 31 fixes (#531 to #538). Settings Email tab visible to
  signed-in users, unknown tab shows a notice instead of silent
  fallback. Stale states fixed: workflow executions, dashboard usage
  badge, Review Queue counts agree with rows, deleted rows leave at
  once, prompt publish seeds content and history. Chat receipt has
  View trace and Retry, history persists across reload per workspace
  and agent. Sidebar footer and guest box no longer hide nav.
  Workflow canvas fits on open, run drawer no longer overlaps the
  inspector, read-only wording is honest, minimap clears attribution.
  Copy and spacing fixes, normal size Connect button, team labels
  wrap. Silent actions now give feedback: prompt rollback, alert
  disable, invite email validation, knowledge search progress.
  Budget, telemetry and dashboard windows are labelled so totals
  reconcile, graphs include workflow runs and agent runs show real
  nodes with tokens and cost.
- Batch 16 raised (#539): pairwise review, code evaluators, thread
  level online eval, prompt experiments, score analytics.
- Dependabot: #512 typescript 7 and #482 vitest 5 still held, CI red.

## v0.4.75 - 2026-12-30

- Batch 15 quality loops (#502), all five items. Review Queue page:
  annotation queue assigns completed runs to a reviewer with thumbs
  up/down plus note and a pending count, stored on the run and shown
  in the trace; guests and viewers cannot annotate. Prompt
  promotion: staging and production labels on prompt versions,
  promote and rollback in one click, agents can bind to a label and
  the run records the label and version that served it. Trace to
  dataset: Add to dataset on a completed or failed run opens an
  editable input and expected output prefill with secrets stripped,
  saved as an eval case. Online eval sampling: workspace setting
  samples a percent of live runs for background LLM judge scoring
  under a daily budget cap, scores on the run and dashboard, off by
  default, guest demo never spends. Alert rules: cost per day,
  error rate and failed run thresholds notify via the Slack Notify
  tool or a webhook, deduped to one alert per incident day, with a
  test alert button.
- Dependabot: merged #508, #509, #510, #511, #483, #485. Held #512
  (typescript 7) and #482 (vitest 5) with CI red, reasons commented.

## v0.4.74 - 2026-12-30

- Sidebar scroll fixes (#526): the "More below" pill is removed, so
  nothing sits against or over a nav label at any scroll position;
  the visible scrollbar is the scroll cue. Sidebar scroll position
  is preserved across navigation, moving only when the active entry
  is fully off-screen, and browser scroll anchoring no longer
  shifts the nav when its content height changes.

## v0.4.73 - 2026-12-30

- Deep UI Dec 30 fixes (#518-#523, #498 partial): prompt save and
  publish update the header, editor and draft state at once instead
  of waiting on a refetch, so no reload is needed to see v2. Sidebar
  "More below" hint sits in a reserved slot and never clips labels or
  the active bar, sidebar scroll is kept across pages, loading text
  reads "Loading Agents..." with its space, dashboard skeleton says
  what is loading, Orchestrators and Admin get distinct icons, and
  the duplicated workspace picker on Prompts and agent picker on
  Evaluations are gone. Agent create blocks submit until providers
  load, so a fast click cannot save the placeholder model. Guest
  Knowledge and Memory show "Sign in to create" like other creates,
  /trash redirects guests to sign in like budget and settings, and
  backend tests prove guest writes are refused. Revoked API keys no
  longer show a grace label and the reveal box clears on revoke.
  IaC, Artifacts and Budget show loading instead of empty or zero
  first paint, executions refresh after a chat run, memory session
  names are kept as typed, and the tools type filter covers every
  tool type including python. Dashboard provider card says plainly
  when no usable provider key is configured instead of implying the
  catalog models can run (#498 stays open for the demo key itself).

## v0.4.72 - 2026-12-30

- Dynamic email: Settings, Email admin page with provider presets
  (Resend, Brevo, Mailgun, SES, Gmail, Custom SMTP), write only
  encrypted password, send test email with inline error, status
  banner. Complete SMTP env wins and locks the form, partial env
  warns and is ignored. Local auth verification (24h) and password
  reset (45min) with hashed single use tokens redeemed by POST,
  rate limits, admin copy link when email is off, guest demo never
  sends mail.
- README rewritten tight: demo and website once, no repetition.

## v0.4.71 - 2026-12-30

- Outbound webhook delivery no longer honours env proxies, so a
  proxy cannot re-resolve the hostname and undo the SSRF pin
  (contributor PR #497, thanks Priyanshu).
- CI hardening (#505): SHA pinned actions, least privilege
  permissions, CI OK aggregator as the required check, workflow
  lint with zizmor and actionlint, dependency review, gitleaks,
  diff coverage gate, migration roundtrip check, OpenAPI breaking
  change check, scheduled pip-audit and OpenSSF Scorecard, nightly
  Firefox/WebKit/mobile e2e, axe accessibility checks, path
  labeler, gentle stale bot, and Prow style slash commands
  (/test, /ok-to-test, /lgtm, /hold, /assign, /label, /close).
  CI can be run by hand from the Actions tab.
- Sidebar brand link accessible name fixed (axe serious finding).

## v0.4.70 - 2026-12-29

- Batch 14 (#495): tools can be duplicated from the list and detail
  view. The copy lands disabled in the same workspace with secret
  values stripped (auth keys, webhook URLs), so it cannot run or
  post anywhere until it is wired up and enabled. Connector tools
  refuse with a named error. The tools list gains a type filter and
  labels tools that cannot run yet as Not configured (Slack Notify
  without a webhook, an auth type with no credential, an http tool
  with no endpoint, web search without a Tavily or Exa secret).
  Test runs show a readable summary line with the raw JSON
  collapsed below it. Pinned egress audit: every client built
  after an SSRF pin now disables env proxies (Slack notify, HTTP
  tool, workflow webhook node, webhook debugger, custom MCP, log
  sinks, governance card fetch, run webhook, pinned connector
  calls, Ollama probe), and embedding calls pin at send time
  instead of check-then-post. MCP tools list walks cursors past
  the first 100, and the Public tab refreshes after a toggle or
  delete.
## v0.4.69 - 2026-12-29

- Deep-UI Dec 29 fixes: a provider outage (502/timeout/unreachable)
  now falls through to the next configured provider instead of
  stopping at the first, custom providers join the fallback chain,
  and the final error names the providers tried. Demo chat stays
  typeable and retryable after a provider failure, with Copy on
  the failed message; only a truly missing demo key shows the
  own-key state. Workflow publish, trash purge/restore and memory
  edit/delete/supersede patch the cache at once, so the page no
  longer reads draft/stale until a reload. Orchestrator Edit opens
  the real editor prefilled with supervisor and members (roles and
  order kept) instead of an empty same-named workflow canvas.
  Sidebar More-below hint no longer overlays nav labels, tab pill
  no longer overshoots neighbours, counts agree (1 chunk/case/
  entry), Gallery says use case, model select shows the full name,
  dashboard failed calls are labelled excluded, IaC prompt count
  says workspace-owned, duplicate artifact names are flagged and
  .pdf artifacts keep application/pdf, telemetry/logs/provider
  dates render day-first with the timezone named.

## v0.4.68 - 2026-12-28

- Deep-UI fixes: publishing a workflow draft activates it, with
  inline publish errors instead of a silent button; palette nodes
  no longer land on the trigger; transform fields accept the
  {"qa": "ok"} object form. /mcp in a browser opens the Studio
  page again. Prompts can be deleted to Trash from list and
  detail, and version history shows a loading state. Team and
  orchestrator dialogs explain the two-active-agents rule and
  activate drafts inline. Trace, cost, dashboard and telemetry
  token totals agree, failed calls are labelled excluded,
  telemetry lists match the 7-day window, logs show dates, and
  Providers reads the 30-day cost summary instead of the latest
  50 calls. Chat failures get Retry and View trace, the composer
  clears the theme toggle, demo chat shows a failed receipt even
  when no run was created, and guest chat falls back to the
  operator env key server-side when the stored provider row is
  missing. Gallery no longer repeats demo templates, the sidebar
  scroll hint is a small pill, invite button says Create invite
  link, artifact rows show date and id, pdf artifacts keep their
  type, eval New Run explains when it is blocked, tool detail can
  delete, memory sessions show their name, and guest create
  buttons say Sign in to create.

## v0.4.67 - 2026-12-28

- Python tool form gains one-click working examples (currency rate
  and weather through the http_request allowlist, orders summary
  offline) that fill code, allowlist, input fields and test data
  together, plus a Fill from code button that reads the https hosts
  out of the code into the allowlist. Tools search now also matches
  description and tags. Monty http_request egress no longer trusts
  env proxies: the connection is pinned to the checked IP, so a
  proxy must not re-resolve the hostname and undo the pin.

## v0.4.66 - 2026-12-28

- Python code tools now run by default on Monty, a sandboxed Python
  subset on this server. No external key or account, works on Heroku
  and self-host. Modal, Vercel Sandbox and E2B providers are removed
  completely, along with the Settings key paste and their env vars;
  tools saved with those names run on Monty instead. Honest subset:
  no numpy, pandas or requests, some stdlib absent. Microsandbox
  (KVM) and Docker+gVisor stay as self-hosted full CPython options.
  New structured CodeRunnerService (profiles, host-function
  capabilities, allowlisted https egress through the SSRF guard,
  host-call audit) is reusable beyond tools. Starter pack gains a
  working Orders Summary Python tool.

## v0.4.65 - 2026-12-27

- Lagging batch 13 (#472): duplicate agent and duplicate workflow in
  one click (copy lands draft; workflow copy gets a manual trigger
  and no schedule, so it never double-fires). Runs list exports CSV
  for cost and quality review. Outcome verdicts carry an optional
  note, the why behind accepted or rejected, cleared with the mark.
  Keyboard shortcuts help on ? and in the command palette. Agents
  and Workflows lists get a search filter.

## v0.4.64 - 2026-12-27

- Deep UI evening batch (#466-#470): guest demo chat streams token
  by token over SSE, Stop keeps the partial with its run receipt,
  failed and approval-parked runs show the receipt too, and chat
  panels sit above the floating theme toggle. Sidebar active
  highlight swaps instantly instead of fading through grey-on-grey.
  Workflow canvas fits at a readable zoom with tighter columns,
  minimap clears the attribution, inspector no longer clips.
  Budget breakdown error no longer claims totals are unaffected
  when they failed too. Formatting: palette result count, dashboard
  spacing, human durations instead of raw ms, MCP paragraph space,
  Logs sentence punctuation, Agent Teams naming everywhere, 404
  page carries logo, brand and its own title.

## v0.4.63 - 2026-12-27

- Run inspector stop sync (#462): pressing Stop in a streaming
  Playground chat now reports the run as cancelled to the inspector
  instead of leaving it on Running while the bubble said Stopped.
  A run that finished a beat before the click keeps its real
  completed status.

## v0.4.62 - 2026-12-27

- Agent chat token streaming (#462): agent runs now stream provider
  chunks live as model_delta events instead of showing typing dots
  until the whole reply landed in one delta. OpenAI-compatible
  providers are called with stream: true (tool-call fragments
  reassembled, a provider that answers plain JSON still yields its
  reply), native Anthropic/Google forward their text at the end, and
  a failure after chunks were shown never falls back over the
  partial reply. Stop cancels the provider call too. Revoking an
  API key marks the row revoked at once instead of waiting for the
  refetch.

## v0.4.61 - 2026-12-26

- Deep UI recheck leftovers (#462): saved Python tool test runs show
  the named sandbox refusal as plain text instead of a generic raw
  JSON error. Command palette has explicit Backup and restore,
  Audit log and Starter pack entries for every user, not only
  superusers. Telemetry audit chain controls are visible disabled
  with the reason for non-superusers. Starter pack is findable by
  guests on Dashboard and Gallery with a sign-in action, and the
  WhatsApp card shows its approval-gated send wording. Members,
  Telemetry and Logs load failures show error and retry instead of
  false empty or not-a-member states, log counters read unknown
  instead of zero, and the Settings profile warning banner is
  readable in light theme. Canvas fit and palette-add centring
  reserve the minimap corner so nodes stay clickable, and the
  responsive sidebar check polls for settled layout with the
  offending element named.

## v0.4.60 - 2026-12-26

- Explicit-zero provider usage (#446): a provider answering usage
  {0, 0} no longer zeroes the cost ledger, budget check or demo
  cap. The zero side is estimated chars/4 like the streaming path,
  priced from the table instead of the untrusted zero cost block,
  and the ledger row is flagged usage_estimated.

## v0.4.59 - 2026-12-26

- Deep UI fixes (#451-#459, plus cheap #446 items): chat drafts
  persist per target and Stop keeps the partial reply with a
  Stopped label and Retry. Saved Python tools test-run through the
  sandbox with a named refusal when no provider is configured, and
  disabled tools stay openable. Canvas runs use the REST execute +
  start path with a longer timeout and named errors, new nodes land
  in view, and the approval inspector placeholder matches its field.
  Orchestrator and team pickers label and block draft agents, and
  failed orchestrator attempts are recorded in the runs list. Stale
  lists after create/edit/delete are fixed across teams, evals,
  agents, tools, knowledge, memory, members and invites, with
  loading states where counts used to read zero. Logs distinguish
  loading, error and empty, audit rows from every writer join the
  hash chain and the log pipeline, audit export/verify is reachable
  from Telemetry and Admin, and the command palette ranks matches
  and finds Logs, Trash, backup, audit, starter pack and AG-UI.
  Rotated API keys keep their expiry and show their grace window,
  and the budget dialog no longer prefills caps. Selected tabs are
  readable, the sidebar hints at more below, role-gated buttons no
  longer flash the wrong state, and the page title says Studio.
  Demo own-key wording, starter pack contents preview and WhatsApp
  approval wording are corrected. Demo reset clears usage rows,
  tool lists page past 100, disabled public tools can be shown, and
  workflow completion refreshes usage.

## v0.4.58 - 2026-12-26

- Modal and Vercel sandbox adapters with Settings key paste (#449),
  browser Pyodide test tier for Python tools.

## v0.4.57 - 2026-12-26

- Batch 12 (#447): Python code tools, WhatsApp, offsite backup, key
  rotation, starter pack, AG-UI, audit chain. Python tools are
  created in the Tools UI with a code editor, typed params and a test
  run, and execute only in a sandbox: Microsandbox (KVM host), E2B,
  or Docker+gVisor, with network off by default and an allowlist
  option. The capability-limited pyodide tier runs only when picked
  explicitly. With no provider configured the tool saves but runs
  refuse, never unsandboxed on the host. Code tools are write/egress
  class and park for approval in agent runs. WhatsApp (Meta Cloud
  API) joins the connector catalog with send text/template actions
  behind approval and a signed, deduplicated webhook queue. Offsite
  backup uploads encrypted, checksummed backups to S3-compatible
  storage with retention and read-back verification. Key rotation:
  API keys rotate with a grace window, encryption and JWT keys
  overlap via previous-key settings, and secrets re-encrypt onto the
  current key from Admin. A one-click starter pack installs real
  weather/currency/QR tools, agents, prompts and a workflow into a
  fresh workspace. AG-UI streaming is served as an API-key gated SSE
  endpoint, the one documented exception to GraphQL/MCP external
  access, same budget and approval gate. Audit rows are hash-chained
  with an export/verify endpoint. Account deletion shows a banner on
  every page. Sidebar brand subtitle now reads STUDIO. Budget Today
  and the breakdown read the same ledger state (#445), paused agents
  disable chat input and guests no longer see the New Suite button
  (#446).

## v0.4.56 - 2026-12-25

- Batch 11: knowledge PDF ingest, A2A card import, backup artifact
  bytes. Knowledge documents can be uploaded as PDF, text is
  extracted per page and citations carry the page number. An A2A
  agent can be imported by pasting its agent card URL (or site
  origin) in Governance; the card is fetched through the SSRF guard
  and imported as a draft agent, duplicates are detected, and the
  rest of #412 is now shipped except AG-UI, which stays deliberately
  unimplemented because external access is GraphQL and MCP only.
  Workspace backups now include artifact bytes and restore brings
  the artifacts back with the rest of the workspace.

## v0.4.55 - 2026-12-25

- Root-cause follow-up to #434: when the primary provider rejects
  the API key (401/403), the gateway now continues the fallback
  chain to other configured providers instead of failing the call
  on the dead key alone, in both the sync and streaming paths. A
  member that failed on a dead key is no longer retried once for
  the same 401. Negative per-agent and per-user budget caps are
  rejected with validation detail like the workspace caps (#439).

## v0.4.54 - 2026-12-25

- Deep UI fixes (#434 to #441). Orchestrator and team runs surface
  the real failure cause (provider/key errors included) in the run
  panel with logs, traces and provider links, instead of a generic
  Internal server error; a member crash fails its task, not the run,
  and all-members-failed names the first cause. Every run path
  (chat, playground, eval, orchestrator, team, workflow, approvals,
  demo guest chat) now invalidates dashboard, budget, breakdown,
  telemetry and recent-execution usage, and Dashboard/Budget show an
  updating indicator while refetching instead of stale totals. Tab
  highlight no longer chases a rebuilding tab strip, Activate and
  orchestrator Delete no longer clip. The sidebar has one scroller
  (the nav), fixed header and footer, and no fade overlap. Eval
  suites can be deleted with their runs (admin, confirm, REST and
  GraphQL), memory sessions delete from the session list, and the
  tools Show disabled toggle shows the true list and count. FastAPI
  422 validation detail is formatted field by field everywhere
  (budget caps, invites), with field errors in the budget form. One
  shared micro-cost formatter keeps $0.000005 visible on every
  surface instead of $0.0000. The 404 and public pages respect the
  saved light theme, guest create buttons say sign in instead of
  looking enabled, read-only inspector controls dim, a paused agent
  reads Paused instead of green Ready, and a stale agent deep link
  explains the demo reseed and links back to current agents.

## v0.4.53 - 2026-12-25

- Signed-in chat receipt and budget truth (#431, #432). Assistant
  replies in signed-in chat now carry a receipt line with duration,
  tokens, sub-cent cost and the run id, on the stream, sync fallback
  and approval-decision paths, matching the demo chat. Run completion
  invalidates the budget, cost breakdown and dashboard stats, the
  budget cache is auth-scoped like dashboard stats so a stale or
  another account snapshot cannot render, and a stale selected
  workspace heals to a real own workspace instead of showing phantom
  zeros. The Budget page names the workspace and the monthly period
  start. Demo chat receipt spacing is fixed, and Settings About shows
  the instance version from the public health endpoint to non-admins
  too, with update status staying admin only.

## v0.4.52 - 2026-12-25

- Deep UI fixes (#422 to #429). Agents can be activated and paused
  from the agent page (chat tab explains a non-active agent), seeded
  preset agents and template agents arrive active. The signed-in
  dashboard never renders guest demo counts and the tools card counts
  registered plus MCP tools. Budget failures show an error with retry
  instead of fake zeros, and the ledger is scanned once. Knowledge
  ingest refreshes the semantic panel, surfaces embedding warnings,
  and document names are searchable. New Approvals inbox aggregates
  connector approvals, runs awaiting approval, and waiting workflow
  executions with a sidebar badge. The guest workflow canvas is fully
  read-only. Teams can be edited and deleted from the Teams page.
  Polish: delete and executions empty-state races, login Create
  account flash, one document title system, API key list insert,
  modal scroll lock, sidebar short-viewport fade.

## v0.4.51 - 2026-12-24

- Governance batch (#409 to #414). MCP firewall: tool name,
  description and schema are pinned by hash on connect and refresh;
  a changed tool blocks runs with the diff shown until an admin
  re-approves, and per-tool argument policy (allowlist, range,
  regex) rejects before any approval card. Policy simulator:
  dry-run a candidate budget, approval mode and tool allow/deny
  policy on past runs with would-block, would-park, would-approve,
  money saved and flipping runs, then promote with a version note
  or roll back. Cost truth: cache read, cache write and reasoning
  buckets price separately, sub-cent precision everywhere, manual
  reconcile against the provider bill with variance flags and
  honest unknown, cost anomaly flags over agent p90. Interop: A2A
  agent card and delegated tasks with an API key under the same
  budget and approval gate, OTel GenAI trace ingest marked
  external; AG-UI stream and import by card URL are a later slice.
  Incident mode: kill switch per agent, tool, connector and API
  key with parked approvals expiring, quarantine with one-click
  restore, evidence pack export with secrets redacted and a
  checksum. Per-agent identity: short-lived signed tokens,
  attenuated scopes, delegation chain in the trace, one-click
  revoke. Panel on the Budget page and the agent Publish tab.
  Details: docs/GOVERNANCE.md.

## v0.4.50 - 2026-12-24

- Usecase proper: demo agents carry their real tools (Code Reviewer
  GitHub Search + Write Code, Brief Writer Word Counter + JSON
  Formatter, Research Analyst Web Search + Web Extract, Support Hero
  knowledge + order lookup) with cited knowledge on. Support Triage
  is a real ticket flow: knowledge and order tool nodes, a condition
  branch, approval, then Slack Notify, which fails honestly until
  its webhook is set. Weekly Digest runs on a schedule, Research
  Brief starts with Web Search, the eval suite links to Support
  Hero, the A/B test links to the Customer Reply prompt, and older
  demo workspaces converge idempotently on refresh. Templates bind
  their tools in one click, Gallery loads your own usecase copy,
  guests get a one-click ticket flow with a receipt, and Connectors
  carries a guided Slack example with no fake credentials.
- Signed-in fixes: Settings and every tab render icon inline with
  text at 36px instead of a huge icon above the label. Canvas
  palette shows loading and failure with retry instead of an empty
  registry, selecting a node opens the inspector, and the footer is
  no longer cut. Connectors host setup is visible to workspace
  admins with copyable env names and redirect URIs. Dashboard shows
  the Teams count, prompt chips read name plus latest or version
  instead of vlatest, knowledge semantic status names its provider
  mismatch plainly, skeletons stay inside narrow screens, the
  sidebar highlights one entry and never overflows sideways, and
  CmdK reaches Knowledge, Admin and the usecase.

## v0.4.49 - 2026-12-24

- Legacy Vector tool retire now also covers the global seed row
  (slug vector-kb-search, no workspace) that live carried, so live
  and demo tool counts match. User workspace tools untouched.

## v0.4.48 - 2026-12-24

- Function design first: every tool carries a design report (score,
  issues with fixes, typed parameter table) plus safety metadata
  derived server-side: read or write, approval, egress, idempotency,
  strict arguments and the visible retry policy. It shows on the
  Tools page, in the tool form as a live preview while typing
  (design-check endpoint, nothing stored), and over REST and
  GraphQL from one derivation. Name, description and schema are
  linted the way provider guidance reads them: verb plus object,
  when to use and when not, every parameter described, enums for
  closed sets, confusable names flagged against workspace peers.
- Deeper tool validation: contradictory schemas (minimum above
  maximum, uncompilable pattern, enum of the wrong type, bad
  default) are refused at save; call arguments are checked against
  enum, bounds, length, pattern, array item type and nested
  required fields before execution.
- Standard tool error shape: failures return error_code, retryable
  and a hint next to the message, plus attempts made and the retry
  policy summary, so the model and the UI see why it stopped.
- Visible retry policy: max retries and backoff are editable in the
  tool form and shown on the tool page. Transient failures only,
  exponential backoff with full jitter, Retry-After honoured and
  capped, writes never auto-retry.
- Smoothness and accuracy: creating or deleting an agent, tool or
  workflow drops the dashboard counts cache so counters are right
  on the next load; a cache hit inside its TTL is labelled
  from_cache with its original time instead of falsely stale.
  Scrollbar gutter is reserved so pages do not jump sideways,
  smooth scrolling and animations respect reduced-motion, nav
  warming also fires on touch, and nav rows transition colors
  only.
- Semantic loop detector: three near-identical calls to the same
  tool (rephrased arguments, token similarity) stop the run with a
  clear reason, next to the exact-repeat and cycle checks.
  Ping-pong between two calls is caught too.
- Save as skill from the run list: completed runs on the agent page
  save as workspace skills, same as the Playground path.
- State panel inside the canvas: typed state variables open from
  the canvas toolbar, no trip back to Overview.
- Agent version history: behaviour changes freeze the previous
  comparable config (capped at 20, secrets scrubbed). The agent
  page diffs current against any stored version.
- Scheduled backup: AGENTOS_BACKUP_INTERVAL_HOURS plus
  AGENTOS_BACKUP_DIR writes checksummed backups from the scheduler
  and keeps the newest files. Admin backup status shows the
  schedule and the last scheduled run. Key rotation stays manual:
  the fingerprint check still guards restores.
- Broad-test fixes: demo preset backfill version actually advances
  so the legacy Vector tool retires on live; seeded demo log rows
  no longer claim a completed run or an old app_version; guest
  dashboard names the demo workspace on GraphQL and REST alike;
  a cache hit inside the TTL is from_cache, not stale; dotfiles
  and missing file paths 404 instead of the SPA shell; product
  name is AgentOS in instance defaults, health and page titles
  (the demo domain keeps its name).

## v0.4.47 - 2026-12-24

- One-click connectors (#415): the host sets one Google/GitHub/Slack
  OAuth app once (env or Connectors > Host setup, secret encrypted
  server-side, never in UI/API/GraphQL/export/logs), workspace
  members connect in one click with their own account. State is
  single-use and member-bound, disconnect revokes best-effort,
  expiring tokens refresh or show Needs reconnect. Paste-your-own-key
  stays as fallback; unconfigured cards say Not set up plainly.
  Connector cards are now just brand logo, name, status and Connect.

## v0.4.46 - 2026-12-24

- Panel system: one shared shell (chat, modal, drawer, alert) with a
  stack manager, focus trap and return, refcounted scroll lock,
  sticky header and footer, phone bottom sheets, and dirty, loading
  and destructive guards. Demo chat is now a right-side panel that
  expands, with a multiline composer, stop, retry, edit-last, copy,
  per-reply receipts, suggestion chips, a per-agent draft kept in the
  tab, and jump-to-latest. Create dialogs and confirm dialogs run on
  the same shell; destructive confirms focus the safe action, ignore
  backdrop clicks, and can require a typed phrase.

## v0.4.45 - 2026-12-23

- GitHub link in the app itself: sidebar header and Settings About
  link to the AgentOS repo for guests and signed-in users, on every
  self-host.
- Structured output validator: the agent edit form sets an output
  JSON schema and retry limit. A broken schema is refused at save
  time; a final answer that misses the schema is retried with the
  problems listed, then the run fails and run detail shows the
  validation result either way.
- Typed state variables: workflow Overview declares state variables
  as string, number, boolean, object, array or json. Transform
  writes are checked against the declared type at run time, numeric
  and boolean template strings are coerced, and a mismatch fails
  the node naming the key and type.
- Answer with receipts: run detail shows the tools used with trace
  step links, knowledge citations, model, tokens, cost, duration
  and output validation, all from stored trace data. Anything not
  recorded says so.
- Skill from success: a completed Playground run saves as a reusable
  skill with instructions, model, tools and the example input that
  worked, secrets stripped. Skills list on the Agents page and turn
  back into agents in one click.
- Agent behaviour diff: the Agents page compares two agents across
  prompt, provider, model, tools, budget envelope, approval mode,
  output schema, memory and knowledge, with differing fields marked.

## v0.4.44 - 2026-12-22

- Dependabot majors (#321, #318): @sentry/react 11 with the old
  restrictive data collection pinned explicitly (v11 removed
  sendDefaultPii and collects more by default), and graphql 17.
  graphql-request 7 cannot resolve next to graphql 17, so the
  frontend GraphQL transport is now a small fetch helper with the
  same timeout, auth, refresh retry and error shape. Partial data
  with errors returns the data, which guest nullable fields need.
- Lethal trifecta checker: the agent page names which tools light
  each leg (private data, untrusted content, exit or state change),
  gives a verdict and lists the mitigations already on. Config
  side companion to the runtime injection policy.
- Temporal memory: facts carry valid_from and valid_to. Supersede
  replaces a fact and keeps the old one as history; search returns
  current facts only, as_of asks what was true then. Pinned facts
  refuse supersede until unpinned. Memory page shows the
  superseded badge and a Supersede action.
- Self-review checklist: items learned from the agent's own failed
  runs (timeout, rate limit, budget, approval, schema, tool,
  provider), shown on the agent page with enable and disable, and
  enabled items ride into each run next to correction lessons.
- Schedules: the next five run times are listed in the schedule
  timezone, and overlap policy is a real choice. Skip drops a fire
  while the previous run is active, queue remembers one fire and
  starts it when the active run finishes, parallel keeps the old
  behaviour. New schedules default to skip in the UI.

## v0.4.43 - 2026-12-22

- Canvas draft (#376): canvas edits (nodes, edges, trigger settings,
  template applies, pinned outputs) autosave to a server draft
  instead of the live workflow. Runs, triggers and Run / Test keep
  using live. Review & publish shows a node/edge diff against live
  before publishing; Discard draft restores the live DAG on the
  canvas with live untouched. Reopening the canvas resumes an
  existing draft, and canvas saves merge with detail-page draft
  fields instead of wiping them.
- Knowledge embeddings (#377): a workspace admin can opt in to
  semantic search on the Knowledge page, picking a provider that
  already has a key plus an embedding model (OpenAI-compatible
  /embeddings). Ingest stores a vector per chunk, search merges
  cosine similarity with the keyword score, and citations stay
  numbered real chunks with a keyword/semantic/hybrid badge.
  No provider configured means keyword search exactly as before;
  a provider failure falls back to keyword with the error shown,
  never a fabricated citation. Reindex embeds older chunks.
  The demo workspace never embeds, so guest search spends no
  provider quota.
- Signed-in visual QA (#378): 375px overflow and clipping fixes on API Keys, Members, About, Backup, Knowledge, Trash, Help and approval edit, plus Trash double-submit guard.

## v0.4.42 - 2026-12-21

- Synced status (#373): the guest dashboard now shows the same usage
  cards and recent runs as signed-in users, read from the same
  workspace ledger block GraphQL, telemetry and logs report, with a
  Runs card added. Demo chat replies show completed status, tokens,
  cost and run id, and a finished demo run refetches the dashboard
  cards. Failed and approval-parked runs keep their real status in
  recent runs. Guests no longer see the workspace management gear,
  the sign-in page hides Create account when registration is closed,
  Evaluations is a normal sidebar entry for signed-in users, list
  icons vary by item type and category, and sign-in buttons are a
  normal 36px height.
- REST is internal only. `/api/v1/*` answers same-origin frontend
  traffic (signed-in session or guest demo) and refuses API keys
  and cross-origin browser requests with 403, preflight included.
  External invocation is GraphQL (X-API-Key) and MCP (Bearer)
  with an API key.
  Webhook triggers, the public workflow form, SSO redirects, and
  health/readiness keep working. README, docs, and the API key
  guide no longer present REST as an external API.

## v0.4.41 - 2026-12-20

- Broad-test bug round: demo chat modal locks body scroll and
  contains overscroll (ChatInterface too, mobile dvh and touch),
  so scrolling chat no longer scrolls the page behind it. GraphQL
  apiKeys is nullable, so a guest mixing it with dashboardStats
  gets partial data instead of a null payload. A successful demo
  chat stamps provider health, so it no longer reads degraded or
  unverified right after answering. Logs export needs sign-in
  (guest gets 401, export buttons hidden for guests). Run log
  events carry provider, model and trace_id, and the demo chat
  response carries run_id. README demo line now says chat runs
  server-side on AgentRouter, with website and demo links.
  Dashboard cache hits report stale with cached_at, and a
  finished run invalidates the cache so counts sync after a run.

## v0.4.40 - 2026-12-19

- Daily QA fixes: the public demo workspace now seeds in a bounded
  boot warmup when demo mode is on, so /health/features no longer
  reports demo "missing" after a restart until the first guest hit.
  Guest dashboard CTAs respect closed registration: invite-only
  instances show sign-in instead of sign-up / create-account links.

## v0.4.39 - 2026-12-19

- Logs management: canonical schema v1 events with secret redaction
  and capture levels (guest forced metadata), local capped store,
  Logs page with polling tail, filters, counters and export. Owner
  sink wizard in Settings with real HTTP adapters for stdout, file,
  webhook, OTLP, S3, Loki, ClickHouse, OpenSearch, GCP Cloud Logging
  and BigQuery, Azure Log Analytics and ADX, AWS CloudWatch and S3
  Athena archive. Bounded queues, DB outbox, retry, circuit breaker,
  dead letters with replay, sampling that never touches audit, error,
  approval or budget events, daily byte caps and GB per day estimate,
  env headless config winning over Settings. Audit stays in the DB
  and is never sampled, a copy rides the pipeline.

## v0.4.38 - 2026-12-18

- Approval integrity: every parked approval carries its own id and a
  fingerprint of the tool definition, approval policy and exact
  args it was granted against. On resume the fingerprint is
  re-checked; if the tool or policy changed while the run waited,
  including a read-only tool becoming a write tool, the write does
  not run on the old approval. The run parks again for a fresh
  decision and the trace records why. Decisions can name the
  approval id they are for, a mismatch executes nothing, and one
  approval can be claimed by exactly one decision, so concurrent
  runs and duplicate clicks cannot cross or double-execute.
  Connector write approvals bind the connection the same way:
  credential rotation or disconnect while parked blocks the run.

## v0.4.37 - 2026-12-18

- Batch 6: tool diet loads hot tools plus a discover_tools search
  when an agent has many large schemas, pre-run cost forecast shows
  p50 and p90 from completed live runs, correction learning turns
  approval edits and rejections into reviewable lessons that only
  enter prompts after approval, and shadow mode compares a new
  version on real inputs with write tools dry-run and a daily cap.
- Provider base URLs are pinned at send time: a custom endpoint is
  resolved once, every answer checked, and the connection goes to
  the checked IP with Host and TLS SNI preserved.
- Health is honest: a decrypting key whose provider did not answer
  reads degraded, an untested key reads unverified, and a named
  default provider with no key is visible and routes to the first
  configured provider. Legacy demo tool drift is retired, and a
  forbidden GraphQL field no longer nulls the whole payload.

## v0.4.36 - 2026-12-17

- Demo chat unavailable state is honest about which failure it is. A
  configured provider that does not answer now says so, instead of a
  generic failure or a wrong no-key message, and the chat box offers
  a session key either way.

## v0.4.35 - 2026-12-17

- Guest pass fixes. A provider with no usable key no longer counts as
  configured on the dashboard, and demo chat says plainly that the named
  provider is unavailable instead of implying a key is ready. Knowledge
  is back in the guest sidebar with search and read-only demo state,
  connectors and MCP show friendly read-only gates instead of raw auth
  errors, prompt detail no longer offers guest write actions, dashboard
  quick actions explore the demo instead of silently opening create
  flows, and the canvas is read-only for guests with nodes landing in
  the visible pane instead of under the palette.
- Icons are distinct across the sidebar, canvas palette and cards,
  connector cards and MCP. Tab pills and page headers stop overflowing
  on narrow screens, page titles follow the route, invites and help
  give guests a sign-in path, artifacts filter and search work by type
  prefix with plain labels, execution lists merge both sources without
  dropping runs, telemetry labels its window and guest limits, cached
  data expires sooner and refetches on focus, and small grammar and
  404 copy fixes land with it.

## v0.4.34 - 2026-12-17

- Demo workspace is complete now. Guests and signed-in demo copies get
  two agent teams, two orchestrators (sequential and parallel), three
  more multi node workflows (Code Review Pipeline, Content Pipeline,
  Incident Escalation, agent nodes only), three knowledge documents
  with cited search, more memory and example artifacts, and one
  disabled example MCP server that is clearly not connected.
  Connectors stay disconnected: the catalog is guest readable and no
  fake credentials are seeded. Already seeded demo workspaces are
  backfilled by name on startup and on ensure, so the live demo gains
  the new presets without waiting for a reset, and the demo summary
  counts teams, orchestrators, knowledge, MCP servers and connector
  connections. Guests can read knowledge and MCP servers on the
  public demo only; every write stays member or admin gated.
- Workflow canvas reads properly at narrow widths. The node palette
  keeps its labels and search instead of collapsing to tiny icons,
  the inspector is a solid panel that only overlays the canvas while
  open below 1400px, Save trigger and the canvas toolbar are normal
  36px buttons instead of a full width pill, the minimap is smaller
  with rounded styled nodes, nodes are wider with a readable default
  fit, and canvas pages get the full content column so the sidebar
  edge is never clipped.

## v0.4.33 - 2026-12-17

- Guest gallery no longer comes up empty on first hit. The demo
  workspace seeds lazily and its published agents are the guest
  gallery, so a guest landing straight on /gallery (or racing the
  app shell after a restart wiped the ephemeral demo database) got
  an empty list. REST and GraphQL gallery lists now ensure the demo
  seed before listing, for guests only. Signed-in users still never
  see demo agents.

## v0.4.32 - 2026-12-17

- Guest visual QA fixes: tab bars are compact and content-sized
  instead of full-width pills (Telemetry Calls and the single MCP
  tab included), the collapsed sidebar keeps a search button, and
  the nav scrolls clear of the footer so Memory is not clipped.
  Page swaps no longer linger on the old page and document titles
  cover Knowledge, Connectors and Keys & Secrets. Closed
  registration now says so in the heading and hides the form
  instead of inviting a signup that cannot succeed. Guests no
  longer see the Publish tab or Unpublish action on an agent.
  Execution Graphs drops the duplicate workspace picker, its load
  button no longer looks enabled when empty, skeletons respect
  reduced motion, and singular counts read correctly.

## v0.4.31 - 2026-12-17

- Preset refresh republishes the gallery snapshot. The gallery
  serves a frozen snapshot, not the live agent row, so refreshed
  preset agents now write a new snapshot version and the detailed
  prompt actually shows in the gallery.

## v0.4.30 - 2026-12-17

- Preset refresh now reaches the live gallery: published preset
  agents still carrying a short old prompt, and seeded demo copies,
  get the detailed templates on startup. Long user edited prompts
  are never overwritten.

## v0.4.29 - 2026-12-17

- Security: guests no longer read other demo visitors' run content.
  The public demo workspace is shared, and demo chat runs land in the
  trace store, so run lists, run detail, streams, executions, traces,
  telemetry and audit logs (REST and GraphQL) now null input, output,
  error, tool payloads and session ids for guest callers. Guests keep
  status, agent name, tokens, cost and duration for the showcase.
  Signed-in members see their runs exactly as before.

## v0.4.28 - 2026-12-17

- Preset prompts are proper templates now. Demo agents, gallery
  templates, public and demo saved prompts, and demo workflow nodes
  each carry role, goal, workflow, hard rules, output format, a
  worked example and edge cases instead of one or two lines. Seeding
  refreshes already seeded public prompts and the public demo
  workspace on startup, so live gallery content updates on deploy;
  user workspaces are untouched.

## v0.4.27 - 2026-12-17

- Buttons use one size scale everywhere: 36px default, 28px
  small, fixed height and no label wrapping. Modal footers wrap
  right-aligned instead of stretching actions into tall pills,
  and the gallery detail modal uses short labels (Chat, Sign in
  to clone, Cancel) in the shared button styles.

## v0.4.26 - 2026-12-17

- Security: first local signup no longer becomes superuser on a
  public demo or after setup already completed. On an ephemeral
  database every restart empties the user table, so the old
  first-user rule would have handed admin to the first visitor
  after each restart despite closed registration. Fresh installs
  still bootstrap their first admin as before.

## v0.4.25 - 2026-12-16

- Portable export and import, hardened. Exports strip secret-shaped
  fields and key-shaped strings and name what was held back,
  references travel by slug instead of source-instance ids, and
  import dry run and real import both return a broken-reference
  report. Imported agents land unpublished, workflows land as
  drafts, tool auth is reported as a reconnect step, never exported.
- Pass^k reliability score. Eval runs can repeat every case k times
  (1 to 8) with fresh context per trial; the summary reports pass^1,
  pass^k and per-case consistency with trial counts.
- Eval publish gate. Publishing an agent draft checks saved eval
  runs for that agent: a pass-rate drop over 10 points blocks
  publish, override needs a typed reason and lands in the audit
  log. No evals means no gate, shown plainly in the review.
- Cost per accepted outcome. Completed runs can be marked accepted
  or rejected; the Budget page shows total spend including failed
  runs divided by accepted runs, per workspace and per agent.
- Budget envelope with graceful landing. Per agent opt-in: at a set
  share of the run cap, remaining turns switch to a fallback model;
  at the cap the run returns a partial result with a next action
  instead of failing and discarding the work.
- Context budget meter. Every model step records estimated context
  tokens by category (system, tool schemas, history, tool results,
  retrieval and memory) next to provider-reported prompt tokens.

## v0.4.24 - 2026-12-16

- Demo assets re-recorded in HD: 1920x1080 video with a visible cursor,
  click ripple and zoom on the exact click, a 960px README GIF, and
  fresh screenshots for dashboard, canvas click-to-map, playground
  trace, connectors, knowledge citations, members, settings About and
  budget attribution. Capture runs in CI against a seeded local-mode
  backend with a local mock LLM (`.github/demo-capture/`), so assets
  can be re-recorded any release.

## v0.4.23 - 2026-12-16

- Click-to-map on the workflow canvas. Every text field in the node
  inspector has a Map a field picker: trigger and form fields, the
  workflow input, and upstream node outputs (with scalar fields
  from the last run or a pinned output) insert the exact
  {{node.field}} token on click, with a preview resolved from
  last-run values. No hand-typed template syntax needed, and the
  raw token stays editable.
- Draft and publish review for agents, workflows and prompts.
  Edits save as a draft that live runs never see, the review shows
  a server-computed field diff with line diffs for long text, and
  publish applies the draft through the normal update path so all
  validation still runs. Prompt drafts publish as the next prompt
  version. Discard drops the draft, live untouched. Viewers cannot
  draft or publish.
- Knowledge page with cited retrieval. Parse preview runs the real
  parser and chunker and stores nothing, so the chunks you see are
  the chunks that get stored, with headings, character offsets and
  warnings. Test search returns numbered citations, and an agent
  with Use workspace knowledge on gets those sources injected as
  [1], [2] with the citations stored on the run. No match says the
  sources are insufficient instead of guessing. Retrieval is
  keyword scoring today, stated plainly, not vector embeddings.
  Deleting a document deletes its chunks at once.
- Connectors over GraphQL. The external GraphQL API now lists
  connectors with connection status and actions (no credential
  material anywhere in the payload) and invokeConnectorAction runs
  read actions immediately for Member+ with a write-scoped key.
  Write actions never run from the key that asked: they park as a
  pending approval binding the exact params, a member approves or
  rejects on the Connectors page, four-eyes applies, and requests
  expire after 24 hours. Poll connectorApproval for the outcome.
  Internal REST and the frontend are unchanged.

## v0.4.22 - 2026-12-16

- Injection policy outside the model. Tool output is labelled
  untrusted in the trace, and once a run has consumed it the run is
  tainted: a destructive or egress tool (write tools, HTTP tools,
  connector and MCP tools, web search) then needs human approval
  even when the agent exempted it or set approval mode to none.
  Opt out per agent with `config.guardrails.injection_policy: "off"`.
- Atomic budget reservations. Reserving a call now writes a held
  reservation row under a per-workspace lock, and held rows count
  against monthly, daily, per-agent, per-user and run caps until
  the call settles into the ledger. Parallel runs can no longer
  race the same cap. Held rows expire after 10 minutes so a crashed
  process cannot wedge a workspace. The Budget page shows how much
  running calls have reserved.
- Approval edit-args UI. The Playground run inspector shows the
  exact pending tool and arguments, editable as JSON, with an
  Edit args and approve action. Invalid JSON is caught in the
  browser; the server still validates edited args against the tool
  schema before anything runs.
- Fork from step. Runs checkpoint after every step, and the trace
  offers Fork from here on forkable steps: a new run continues from
  that exact context, optionally with an edited instruction, and
  the original run stays untouched. Runs from before per-step
  checkpoints get a clear error naming the forkable steps.
- Cost attribution. The ledger stamps the tools each model call
  invoked, and the Budget page now breaks spend down by tool
  (split evenly across tools a call invoked), by run outcome and
  by trigger source, plus cost per completed run. Same numbers on
  REST and GraphQL.
- Empty Memory and Evaluations pages teach the first step: what
  memory is for, how to save or create a session, how suites,
  cases and runs fit together, and the Make test from run shortcut.

## v0.4.21 - 2026-12-16

- Contrast pass. Muted text tokens now meet WCAG AA in both themes
  (the dark muted step was 2.6:1 across 528 small-text uses), light
  mode status colours use darker steps, icon buttons are bigger and
  the unnamed ones got labels, toasts announce politely and the
  confirm dialog is a proper alertdialog with Escape to cancel.
- Trash. Deleted agents, workflows, prompts and tools land in a
  workspace Trash page (admin only) with restore and permanent
  delete behind a confirm. Delete toasts carry an Undo button.
  Nothing auto-deletes: items stay until restored, permanently
  deleted, or the workspace or account goes away. Restored agents
  and workflows come back as drafts.
- Help page in the sidebar footer: instance version, support routes
  and a bug report form that previews exactly what gets filed
  (version, page path, browser, workspace role, no secrets) and
  opens a prefilled GitHub issue or copies the text.
- Privacy page tells the truth: bcrypt hashes for local accounts,
  Firebase hashing where Firebase is used, Heroku and Firestore on
  the hosted instance, self-host database choices, trash and log
  retention, export redaction, and the real contact route. There is
  no support email and the page no longer implies one exists.

## v0.4.20 - 2026-12-16

- Reauth codes and tokens are single-use now. The purpose-bound
  reauth token is consumed by the action it authorizes instead of
  being replayable for its whole 5 minutes, TOTP codes cannot be
  replayed inside their validity window, backup codes stay one-time,
  and 5 wrong TOTP or backup guesses lock code verification for 15
  minutes. Email codes, the export download token and the deletion
  cancel token were already single-use, purpose-bound, hashed and
  expiring; tests now pin all of it.
- Firebase reauth checks the bound subject, not just the email. A
  fresh token for the same address from a different Firebase account,
  or with an unverified email, no longer reauthenticates the account.
  Sign-in already bound the provider subject immutably and required
  a verified email; this closes the same hole on the reauth path.
- Dependabot security bumps merged: react-router 7.18.7,
  websocket-driver 0.8.3, cross-spawn 7.1.2, follow-redirects 1.16.3,
  re2js 2.11.0, undici 8.14.1, axios 1.22.0, vitest 4.1.11.

## v0.4.19 - 2026-12-16

- Security audit round 2. Stored provider keys never go to a
  caller-supplied URL, email is no longer profile-editable, and
  API keys are session-only for 2FA, profile, invites, workspace
  creation and provider probes. Backup code regeneration needs a
  current code. GraphQL tool execution follows the same approval
  gate as REST and MCP, and tool deletion needs admin.
- Tool auth config never serializes any more, only whether one is
  saved. MCP readOnlyHint claims never exempt a tool from
  approval, slack-notify uses its configured webhook only, and
  the HTTP connector key is bound to the configured origin.
  A/B tests, evaluations, webhook debugger and IaC import check
  resource workspace and role. GraphQL limits cap aliases and
  expensive fields and memoise fragment costing. Deletion-due
  accounts are refused on GraphQL and optional-user paths too.
  Account export redaction is broader.
- API keys default to read-only with expiry capped at a year.
  Legacy keys with no stored scopes are capped at read+write,
  never admin; rotate them into explicitly scoped keys. SSO now
  trades a one-time code over POST instead of putting session
  tokens in the URL. Docs are DEBUG-only, HSTS works behind the
  proxy, persisted query cache is an allowlist, secret refs are
  refused in agent system prompts, artifacts use UUID storage
  keys with safe content types, and schedules recheck creator
  membership, with a 50 enabled cap and 5 minute minimum
  interval.

## v0.4.18 - 2026-12-16

- Member role and invite security hardened. Only the owner can grant
  admin, by role change, direct add or invite, and only after fresh
  reauthentication for that purpose. Admins invite and manage viewers
  and members only: they cannot promote anyone to admin, touch a peer
  admin or the owner, or resend/revoke an admin invite. Invites are
  capped (50 pending per workspace, 20 sends per inviter per day),
  personal and demo workspaces take no invites or added members,
  inviting an existing member is refused, spent invite links stay dead, invite list and access log are admin-only,
  and blocked escalation attempts are audit logged. Role strings are
  normalised and extra fields rejected on member and invite writes,
  REST and GraphQL alike. Demoted or removed members lose admin
  surfaces immediately, including through API keys; API keys cannot
  grant admin or transfer ownership at all.
- Ownership transfer is multi-step, never one click. The owner
  reviews their sessions and API keys, chooses whether keys are
  revoked on completion, types the workspace name and new owner
  email exactly, and reauthenticates. The new owner must accept
  within 7 days (or decline), then a 24 hour cooling period runs
  during which the current owner can cancel. Ownership moves only
  after accept plus cooling, completing on next workspace access;
  until then the current owner stays owner and the new owner has no
  owner powers. One pending transfer per workspace, attempts are
  rate limited, personal workspaces cannot be transferred, and every
  step is audit logged.

## v0.4.17 - 2026-12-16

- Runs survive a deploy now. Every background run (agent, team,
  orchestrator, workflow, webhook, schedule, rerun) writes a job row
  to a durable run queue before it starts, with a lease, heartbeat,
  and attempt cap. After a restart, queued jobs and expired leases
  are picked back up: agent runs resume from checkpointed messages,
  workflows resume from their snapshot, and a run that was waiting
  on an approval is parked back at awaiting approval, never
  auto-approved. Jobs that keep failing dead-letter with the reason
  on the run instead of sitting in running forever. Honest limit:
  at-least-once, so a tool call in flight at the kill can run again;
  completed checkpointed steps do not repeat. Still one web process,
  no separate worker. Config: RUN_QUEUE_ENABLED,
  RUN_QUEUE_MAX_CONCURRENT, RUN_QUEUE_LEASE_SECONDS,
  RUN_QUEUE_MAX_ATTEMPTS.
- The scheduler stops reading whole collections every minute.
  Workflow ticks, run schedules, budget period rows, dashboard live
  counts, and the retention prune now use targeted queries
  (query_filters and query_range on all four backends). Firestore
  pushes the filters down; the composite indexes are in
  firestore.indexes.json and need deploying for the full quota
  saving, with a safe fallback until they exist.
- Schema version gate: the stored schema version is stamped on boot,
  an older stamp migrates in order, and a newer stamp refuses to
  serve (503, /ready not ready, /health stays up) instead of running
  old code on new data. AGENTOS_ALLOW_NEWER_SCHEMA=true is the
  documented escape hatch. See docs/UPDATING.md.
- Release image and lockfile: tagging vX.Y.Z publishes
  ghcr.io/bunnysayzz/agentos with semver and sha tags plus a digest
  and sha256 checksum artifact. backend/requirements.lock pins 121
  packages; both Dockerfiles and CI install the lock, and CI fails
  if a direct dependency is not pinned in it. The first GHCR package
  starts private and has to be made public once by the owner.
- Self-host docs tell the truth now: Firebase is optional where it
  was wrongly listed as required, render.yaml no longer carries a
  hardcoded deployment URL or Firebase project id, and
  docker-compose.prod.yml keeps SQLite and artifact data in the
  agentos_data named volume so it survives restarts and upgrades.

## v0.4.16 - 2026-12-16

- Backup and restore are real now. Admin page Backup section (and
  `python scripts/backup.py`) downloads one checksummed file with the
  whole instance, verifies a file without writing, and restores with
  a typed RESTORE confirm in merge or replace mode. Sessions and
  one-time codes never come back from a restore. Secrets stay
  encrypted in the file: the manifest carries an ENCRYPTION_KEY
  fingerprint, a mismatched key is refused unless forced, and
  docs/BACKUP.md covers key escrow and restore drills.
- SSRF guard hardened everywhere a user URL is fetched: webhook
  subscriptions and deliveries, the webhook debugger, workflow
  deliver nodes, Slack notify, HTTP tools, the HTTP connector and
  custom MCP servers now resolve DNS at registration and pin the
  connection to the checked IP at send time (Host and TLS SNI keep
  the typed name), so DNS rebinding cannot swap in a private
  address. Mapped IPv6, NAT64, 6to4, Teredo, obfuscated numeric
  hosts, embedded credentials, internal suffixes and single-label
  names are refused. An MCP SSE stream that points its POST
  endpoint at another origin is refused instead of followed with
  auth headers attached. Redirects are not followed silently.
- Nobody approves their own action when a second approver exists.
  The run starter cannot approve the parked tool call, workflow
  executions follow the same rule, and a member confirming their
  own connector write is not approval: direct connector writes are
  admin/owner work, members go through an agent run another member
  approves. A one-person workspace keeps working: the sole member
  may self-approve and the audit log flags it solo_fallback.
- Audit log covers the security story now: login success and
  failure (local, Firebase, SSO, 2FA), signup, logout, API key
  create/revoke, member add/remove/leave, role changes, invites,
  ownership transfer, approval decisions and blocked
  self-approvals, backup create/verify/restore, and admin account
  deletion, next to the existing export/delete and tool-call
  events. Secret-looking detail values are redacted.

## v0.4.15 - 2026-12-16

- Update notices: Settings has an About tab with the current version,
  the latest release, and manual upgrade steps for Docker Compose,
  Heroku, and source installs, with a back-up-first warning
  (database plus ENCRYPTION_KEY). Admins get a small dismissible
  banner on the dashboard and in About when a newer release exists,
  urgent red for security releases. The check is admin-only, cached
  6 hours, sends no telemetry or user data, fails quietly offline,
  and can be turned off with AGENTOS_UPDATE_CHECK_ENABLED=false or
  AGENTOS_OFFLINE_MODE=true. AgentOS never auto-updates. See
  docs/UPDATING.md.

## v0.4.14 - 2026-12-16

- Account pre-claim hole closed. An unverified email can no longer
  create an account, link a Firebase or SSO identity, accept an
  invite, or claim admin. The provider subject binds to the account
  and a different subject for the same email is refused instead of
  overwriting the old one. SSO sign-in with no email_verified claim
  counts as unverified. Local password signups start unverified and
  never become admin by email match alone; the first account and the
  setup-token admin claim still work, and a local invitee verifies
  with the invite link. Existing verified users sign in as before.
- Rate limits cannot be dodged with a spoofed X-Forwarded-For header.
  Only the address the trusted proxy appended counts (rightmost entry
  on Heroku, TRUSTED_PROXY_HOPS to configure), across auth, demo
  chat caps, public forms and GraphQL. Rotating fake addresses no
  longer mints a fresh bucket.

## v0.4.13 - 2026-12-16

- Fresh accounts get a real first step. The dashboard getting-started
  checklist was gated on having no workspace, but Personal is
  auto-created, so it never showed and new users landed on an empty
  dashboard. It now gates on actual progress: add a provider, create
  an agent (template in one click), run it in the Playground, with an
  optional connect-a-connector step. Each step links straight to the
  page that does it, the next step is marked, and the checklist is
  dismissible per user and disappears for good once setup is done.
  Guests still get the demo only. Memory and Evaluations empty states
  now say what to do next. Repo security is on: Dependabot alerts and
  security updates, private vulnerability reporting, CodeQL default
  setup, and branch protection on main. SECURITY.md now points at the
  enabled private reporting channel.

## v0.4.12 - 2026-12-16

- Workspace members are manageable now: visible Remove with a confirm
  naming the member, role change, Make owner (transfer), Leave
  workspace, last active per member, and an access log. Admins manage
  members and viewers only; only the owner touches an admin; nobody
  removes or demotes themselves. Removal cuts access right away,
  session and API keys included, and cancels pending invites to that
  email. Pending invites get Resend (fresh link, old one dead) and
  Revoke. Sidebar Teams is Agent Teams now, and a Members entry sits under
  Invites in the sidebar opening the same member controls for the
  selected workspace.

## v0.4.11 - 2026-12-16

- Account deletion and data export are locked down. Being signed in is
  no longer enough: both need fresh reauthentication (password,
  authenticator code, emailed code, or a fresh Firebase sign-in).
  Deletion is multi-step with typed DELETE plus email, then only
  schedules a 7-day grace period: other sessions are revoked and API
  keys disabled immediately, and it can be cancelled until the grace
  period ends. Export uses a single-use 5-minute download token and
  secret values are redacted, never exported. The old one-call delete
  and export endpoints (REST and GraphQL) are disabled, API keys
  cannot use these routes, and every step is audit logged and rate
  limited.

## v0.4.10 - 2026-12-16

- Settings API Keys redesigned: keys list first with one Create key
  button, name plus scopes (read and write by default, admin opt-in)
  plus expiration (90 days by default) on create, full key shown once
  with copy, rows show masked prefix, scopes, created, last used and
  expiry, revoked keys separated. MCP connect moved below the keys
  with an in-place explanation, copyable server URL and copy-ready
  client configs. The duplicate create link that pointed back at the
  same tab and the raw /mcp landing link are gone.

## v0.4.9 - 2026-12-16

- Loader proper use: the logo loader is logo only now, no bar and no
  text under it, and it shows only on first boot and session restore.
  In-app navigation keeps the sidebar and paints content or a
  content-shaped skeleton in the first frame, no fade-in from blank.
- Opening a functionality no longer waits cold: every sidebar page
  warms its chunk one at a time on idle, and hovering or focusing a
  sidebar entry also prefetches that page's main list data, so the
  click lands on content instead of a skeleton.
- Stuck skeletons bounded: timed-out and 4xx list queries no longer
  replay behind a skeleton for up to ~90 seconds, they settle into
  the error card with Retry. Tools loads its workspace, public, and
  MCP lists in parallel instead of per tab, filter and toggle changes
  keep the previous list on screen, and Evaluations gets real
  loading and error states instead of a false empty list.

## v0.4.8 - 2026-12-16

- Loading mark replaced with the approved logo recreation: robot head
  floats, eyes blink, the five platform tiles light in sequence,
  indeterminate bar, no fake percent and no artificial delay. Used only
  where real loading happens (route chunks, session restore); small
  inline spinners are unchanged. Dark mode lifts the platform edges,
  reduced motion shows the static mark.

## v0.4.7 - 2026-12-16

- Logo loading animation traced from the AgentOS logo itself:
  liquid fill rising and waving inside the outline, light sweep and platform-tile variants, logo stays
  still with no spin or zoom, pure CSS, reduced-motion safe.
  Route loading uses the liquid variant.

## v0.4.6 - 2026-12-15

- 100-gaps batch 2: typed team handoffs (task, context, constraints,
  expected output, artifacts) stored on the trace and shown as what
  the next agent saw, tool-use verification flags final answers that
  claim tool work that never ran, Make test from run saves a real run
  as a regression case with its tool trajectory and evals fail on a
  wrong path even with a right answer, Replay run re-runs a finished
  run with replay lineage on the trace, memory inbox (agent-proposed
  facts wait pending, approve or reject, provenance shown), pinned
  memory survives compression and session clear, memory entries are
  editable in place.

## v0.4.5 - 2026-12-15

- 100-gaps batch 1: connection health truth for connectors,
  providers and MCP (healthy, stale, error, not tested, last checked,
  last error, never fake connected), budget reservation caps the
  actual provider call and counts tool schemas, tool-call turn cap
  and cycle detection, approvals show redacted args, reason and
  expiry and record approver audit, write tools are idempotent and
  never auto-retry, webhook dedupe claims before start and separates
  test from production, scheduler heartbeat and missed-run alert,
  gallery clone remaps connector tools to the target connection and
  shows the setup checklist on the agent page, Teams header guides
  to create an agent first when the workspace has none.

## v0.4.4 - 2026-12-15

- Workspace sync round 2: workflow nodes cannot reference another
  workspace, viewers cannot run, draft agents cannot run anywhere,
  invites and role changes cannot grant or demote owner, ownership
  transfer, workspace delete cleans credentials and secrets,
  Personal cannot be deleted or duplicated, gallery demo is
  guest-only and clones land in the selected workspace, removing
  the last MCP tool stays off, run totals include child spend,
  preflight counts write tools and loop iterations, Teams guides
  to create an agent first.

## v0.4.3 - 2026-12-15

- Sync fixes: Playground no longer poisons the Teams and
  Orchestrators cache, canvas team and orchestrator pickers list
  again, tool delete, memory consolidate and telemetry create hit
  the right backend contract, and an invited Personal workspace
  never becomes the signed-in default.

## v0.4.2 - 2026-12-15

- Signed-in users always get a Personal workspace and land on it,
  even when the account only had a seeded or team workspace before.
  Other workspaces stay switchable, the demo stays guest-only.
- Removed the old seed script that created a named workspace for one
  specific account.

## Unreleased

- PRism config is now live on main (.prism.yml, merged in PR #44).

## v0.4.1 - 2026-12-14

- Connectors page works for guests again: the catalog read is
  guest-readable on the public demo workspace (sign-in link instead
  of a connect button), matching the other demo lists. Connecting,
  testing and running actions still need an account.
- Version reporting fixed: /health, /ready, the API root and the
  package versions now report the release version instead of
  sitting at 0.1.0.
- Connectors tab title and the "1 tool" label on agent cards.

## v0.4.0 - 2026-12-13

- Connectors: SDK plus HTTP, GitHub, Slack, Telegram, Discord,
  Notion, Google (Gmail, Calendar, Drive, Sheets) and read-only
  Postgres. Connected actions become agent tools; write actions
  stop for approval. Credentials are encrypted at rest and never
  returned to the frontend.

## v0.1.0 - 2026-12-01

- Local mode: full use with no account and no Firebase. `LOCAL_MODE=1`
  (or `AGENTOS_MODE=local`) signs in automatically as the local user
  (`local@agentos.local`) with a default `local` workspace.
- SQLite storage backend: `STORAGE_BACKEND=sqlite` is the default in local
  mode; shared mode keeps Cloud Firestore. No PostgreSQL.
- Dynamic key generation: signing and encryption keys are generated
  automatically in local mode, so no secrets need to be configured to run
  locally.
- Docs: new `docs/README.md` entry point; the README now documents local
  mode and the Firestore/SQLite storage choice; new `CODEOWNERS` file.
