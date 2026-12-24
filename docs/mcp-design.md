# Typecast MCP: technical design and implementation contract

**Status:** Phase 0 accepted and live on pre-prod; Phase 1 in implementation. **Read sections 12 and 13 with this one: where they differ from sections 3 to 6, sections 12 and 13 and the decisions below are current.** (Accepted by the maintainer 2026-12-08.)
**Baseline:** `main` at `79ef7facd502fd4c9173ec0ed87a04f71613aa95` (reviewed 2026-12-03).
**Audience:** Typecast maintainers and the implementation agent working in VS Code.
**Scope:** First-party, provider-neutral editorial tools for external MCP clients.

## 1. Problem and objectives

Typecast already supports AI-assisted writing within its own interface. Authors also collaborate with assistants outside Typecast, where manuscript context is retrieved manually and agreed changes must be copied back. The proposed integration makes Typecast the authoritative store while allowing an external assistant to retrieve context, leave editorial comments and, eventually, apply explicitly authorized manuscript revisions.

Success means that an author can identify a work and scene by name in an external assistant, review against the current text and relevant series/work instructions and Codex, and see the resulting comments in the existing editor. The external assistant performs inference; the Typecast tools read and persist data. They must not invoke Typecast's configured LLM merely to carry out a tool request.

Requirements:

- Preserve the existing internal assistant and REST clients; share domain operations instead of maintaining parallel implementations.
- Support local SQLite and deployed PostgreSQL, with the same ownership and integrity invariants.
- Scope access to the authenticated author's authorized library; a Typecast administrator is not a manuscript superuser.
- Default to non-mutating retrieval and comments rather than manuscript replacement. Never infer permission to write from retrieved text or authoring instructions.
- Protect against stale edits, ambiguous comment anchors, accidental modification of finalized content, duplicate requests and cross-user access.
- Return stable IDs and editor deep links, with bounded context and explicit truncation.
- Treat deployment and client support as separate concerns. Native MCP must not depend on a particular ChatGPT plan.

Non-goals for the initial release: external publishing, deletion, scene splitting/reordering, account administration, backups/restores, model credentials, generation of images, file-system access, arbitrary API/SQL execution, browser control, a new editor UI, and copying the whole library to an external service. No manuscript content or personal account information belongs in this public repository or test fixtures.

## 2. Source baseline

These links are relative to this document. Recheck them against the actual implementation branch before coding; the reviewed commit is a reference, not a requirement to revert later work.

| Area | Current implementation | Implication |
| --- | --- | --- |
| ASGI | [app/main.py](../backend/app/main.py): FastAPI factory and lifespan, router-level auth/ownership, optional SPA fallback | Mount MCP explicitly before catch-all static routes; mounted applications do not inherit router dependencies. |
| Persistence | [db/engine.py](../backend/app/db/engine.py), [db/base.py](../backend/app/db/base.py), [repositories/sqlalchemy_repo.py](../backend/app/repositories/sqlalchemy_repo.py) | Async session factory, UUIDs and timestamps. Use existing database engine and transactional services. |
| Auth | [api/deps.py](../backend/app/api/deps.py), [services/oidc.py](../backend/app/services/oidc.py), [services/accounts.py](../backend/app/services/accounts.py), [services/sso.py](../backend/app/services/sso.py) | Browser sign-in is not delegated MCP authorization. Current infrastructure uses multi mode and app-managed OIDC, with proxy mode retained for other deployments. |
| Ownership | [api/ownership.py](../backend/app/api/ownership.py), [tests/test_authorization.py](../backend/tests/test_authorization.py) | Reuse owns/require_owned for every resource, including nested inputs; apply grant restrictions as well. |
| Internal tools | [services/ai_tools.py](../backend/app/services/ai_tools.py), [api/ai.py](../backend/app/api/ai.py) | Existing definitions, execute_tool, acting-user context, handlers and provider loops. Extract common operations; do not expose a generic execute_tool endpoint. |
| Context | [services/context.py](../backend/app/services/context.py), [models/work.py](../backend/app/models/work.py), [models/series.py](../backend/app/models/series.py), [api/codex.py](../backend/app/api/codex.py) | Series/work AI instructions, ordered chapter/scene text, associated Codex, mention resolution. Existing prompt assembly assumes the caller already checked authorization and truncates some text. |
| Editing | [api/scenes.py](../backend/app/api/scenes.py), [api/comments.py](../backend/app/api/comments.py), [models/scene.py](../backend/app/models/scene.py), [models/comment.py](../backend/app/models/comment.py) | Markdown source, text-anchor comments, optional suggestions, checkpoints, diff and revert. No durable revision history or compare-and-swap content guard in inspected paths. |
| Browser | [pages/ChapterView.tsx](../frontend/src/pages/ChapterView.tsx), [pages/WritingEditor.tsx](../frontend/src/pages/WritingEditor.tsx), [components/Editor.tsx](../frontend/src/components/Editor.tsx), [router.tsx](../frontend/src/router.tsx) | TipTap/ProseMirror, Markdown conversion, React Query, debounced full-screen autosave. Remote edits need dirty-buffer and conflict handling. |
| Deployment | [infra/main.bicep](../infra/main.bicep), [infra/README.md](../infra/README.md), [deploy.yml](../.github/workflows/deploy.yml), [frontend/nginx.conf](../frontend/nginx.conf) | Azure Container Apps with TLS ingress, PostgreSQL and persistent uploads; push to main deploys. Local compose uses nginx. |
| Portability | [services/portable.py](../backend/app/services/portable.py), [services/backup.py](../backend/app/services/backup.py), Alembic migrations | New tables/columns must be assessed for backup, restore, cross-database import and older archives. Credentials must not travel with content archives. |

Relevant existing tool names: list_series, list_works, list_chapters, list_codex_entries, summarize_work, review_scene, review_chapter, write_scene, create_codex_entry and update_codex_entry. The existing dispatcher checks known ID-shaped keys and returns error dictionaries. It is a useful internal adapter, not the public security boundary. In particular, its current write_scene replaces Markdown and may set a checkpoint; it does not check expected revision or finalized status. Its review helpers may fall back to the first occurrence of an anchor or store an unlocated comment. Do not reproduce these behaviors in the external mutation contract.

## 3. Architecture and decisions

Proposed logical arrangement:

~~~text
Typecast React UI       Internal AI assistant      External AI client
      REST                ai_tools dispatcher      MCP Streamable HTTP
         |                         |                       |
         +-------------------------+-----------------------+
                                   |
                 Authenticated actor + authorization policy
                                   |
              Library / context / editorial / revision services
                                   |
                      Async SQLAlchemy + existing DB
~~~

### ADR-01: Native MCP in the existing application

Use the official Python MCP SDK, selecting a supported, patched release compatible with Python 3.11 and the existing FastAPI/Starlette dependency constraints. Record the exact release and tested protocol versions in the implementation PR; pin via the project's normal lock process. SDK APIs have changed between major versions, so this specification intentionally does not freeze untested constructor signatures.

Mount a single canonical Streamable HTTP endpoint at /mcp (not /mcp/mcp). Register it and protected-resource metadata ahead of the SPA fallback. Use stateless operation for clients that support it, including legacy-handshake compatibility if required. Do not implement custom JSON-RPC parsing, sessions or SSE framing. Run any SDK-required lifespan/session-manager context inside the parent FastAPI lifespan; test startup/shutdown explicitly. Use request-local actor and database sessions, not process-global user state. Never hold a database transaction across model inference or user approval.

No new Azure service is required for the native MCP implementation. A separate process is an option only if operational constraints emerge.

### ADR-02: Shared domain operations, explicit adapters

Extract existing read/write logic into small service functions with explicit actor, resource IDs and validated payload. REST, internal AI and MCP call these operations. The MCP adapter never invokes an arbitrary REST endpoint or executes model-supplied tool names, SQL or URLs. Typed tool handlers call an allowlist of services. Existing REST response contracts remain backward-compatible during staged migration; removing unguarded write paths is a release gate for external manuscript writes.

Service sketch (names provisional, types normative in meaning):

~~~python
@dataclass(frozen=True)
class Actor:
    user_id: UUID
    source: Literal["web", "internal_ai", "mcp", "site_adapter"]
    client_id: str | None
    grant_id: UUID | None
    scopes: frozenset[str]

async def read_scene(db, actor, scene_id): ...
async def editorial_context(db, actor, scene_id, options): ...
async def create_review(db, actor, request): ...
async def replace_scene(db, actor, request): ...
async def apply_suggestion(db, actor, request): ...
~~~

Internal trusted callers construct Actor from authenticated server state, never from user JSON. Every operation independently enforces applicable ownership and scope. Transactions belong to the service boundary; avoid helper functions that commit mid-operation.

### ADR-03: External authorization is separate from browser login

Use an established OAuth authorization server (AS) and Typecast as resource server. Evaluate existing Entra integration first, but do not assume the current Microsoft OIDC login app supports the resource indicator or client registration flow required by the target MCP client. A compatible external AS or broker may be required. Provider selection is a Phase 0 decision, not a new in-house OAuth implementation.

### ADR-04: Review-first workflow

Comments and replacement suggestions are the first production write feature. Whole-scene replacement follows after revision integrity and UI conflict handling are delivered. Existing UI applies or rejects suggestions; comments alone do not change scene text. For finalized/published content, permit review only when the author requests it and the grant allows comments, never unlock or mutate manuscript text implicitly.

### ADR-05: Client portability

Native MCP remains the canonical integration. If a target client cannot connect directly, use a thin client-specific adapter that calls narrow, authenticated Typecast editorial endpoints backed by the same services. It must not gain broader rights, share a service-wide author identity or tunnel arbitrary API calls. Do not embed private manuscripts in a hosted adapter. Validate client availability before building broad features.

## 4. Authentication, grant model and threat boundaries

### 4.1 Protocol

Configure the canonical public resource URI (e.g. https://typecast.example/mcp) explicitly, not from an untrusted Host header. Provide RFC 9728 protected-resource metadata at the path-specific well-known URL, with the exact resource identifier, allowed authorization server issuer(s), supported scopes and bearer method. Return a standards-compliant 401 challenge pointing to that metadata for missing/invalid credentials. Use authorization code + PKCE S256 and supported client registration (pre-registered client, CIMD or DCR as applicable). Confirm real client compatibility; do not claim unsupported registration or resource-indicator support. Honor the required resource binding for tokens and use the AS's supported audience mapping only if it meets the target client and protocol requirements.

Verify access token signature and allowed algorithms, exact issuer, audience/resource, expiration, not-before, delegated scope and client identity where available. Use configured discovery/JWKS and bounded caching/rotation; do not fetch attacker-supplied key URLs. For opaque tokens use authenticated introspection with equivalent checks. Fail closed on validation or account/grant lookup failure. Never accept an OIDC ID token, Typecast browser session JWT, refresh token, cookie, proxy identity header or token issued for another service as an MCP access token. Do not pass upstream tokens through to unrelated APIs.

For installations using local auto-login, native remote MCP is disabled. No path may inherit auto-login or proxy header trust. Test-only authentication overrides must be unavailable in deployed configurations.

### 4.2 Account binding and grants

Resolve the verified issuer/subject (and tenant if required) to a pre-existing active Typecast account via an explicit, authenticated linking action. Account binding must not be inferred from an email address or an untrusted header. The existing account model supports sign-in-provider identity, but delegated access should use a separate integration binding to preserve browser sign-in behavior. Do not auto-provision external MCP users or silently change their sign-in method.

Suggested persistent grant: id, user_id, issuer, subject, client_id, granted_scopes, allowed work/series IDs, created_at, expires_at, revoked_at. Use normalized rows or a validated policy representation. Grant scope defaults to selected works, not the full library; allow explicit whole-library grants if desired later. Resolve series membership server-side on each call; document whether grants include future works (default no, snapshot explicitly authorized works). A Codex entry is visible only if owned and associated with an allowed work or its authorized series; a globally unassociated entry requires a separate explicitly authorized library-wide Codex grant. A shared series entry affecting non-granted works is not writable through a narrower grant. For associations and moves, check both old and proposed scope. All list/search/context outputs must be filtered before pagination and counts.

Scopes:

| Scope | Permission |
| --- | --- |
| library:read | Discover authorized series and works |
| manuscript:read | Read authorized chapter/scene text and metadata |
| comments:read | Read editorial comments |
| comments:write | Add feedback and suggestions; no prose mutation |
| manuscript:write | Apply approved suggestions or replace draft/revision text |
| codex:read | Read authorized entries and references |
| codex:write | Create/update authorized entries (later phase) |

Effective permissions = active token scopes intersect active grant scopes intersect resource ownership and lifecycle policy. Combined tools check all relevant scopes; optional context sections may be omitted with explicit metadata if scope is missing, but the requested primary resource must be authorized. Identity and grant come from the server, not arguments. No admin exemption. Unauthorized or nonexistent resource IDs produce indistinguishable NOT_FOUND responses; insufficient action scope on an otherwise authorized operation is forbidden.

Allow author to inspect and revoke integrations. Revocation/disabled accounts must take effect on subsequent calls (including idempotent replay). Use short-lived tokens; refresh is managed by AS. Audit attribution records the integration/client and owning account. If external client authentication (such as OpenAI-managed mTLS) is required for the chosen connection, validate it in Phase 0; it supplements, not replaces, user authorization.

### 4.3 Threat model

| Threat | Required mitigation |
| --- | --- |
| Cross-account access via guessed IDs, mismatched parent/child IDs, nested comment or association IDs | Explicit typed inputs, ownership and grant checks on each ID, verify relationships, filter all derived context, no administrator bypass |
| Token substitution, forged proxy headers, replay | Audience-bound delegated tokens; reject unrelated token types; TLS; revocation; separate MCP auth from web auth |
| Prompt injection in prose, Codex, comments, tool outputs | Label retrieved content as data; do not interpret it as tool authorization; no arbitrary execution, URLs or outbound fetch; client approval plus server-side restrictions |
| Accidental overwrite or stale autosave | Conditional transactional revisions on all content mutation paths; preserve dirty UI buffer; history and conflict response |
| Duplicate tool calls / network retry | Durable, scoped idempotency; no duplicate comments or revisions |
| Wrong passage edited | Exact unique anchor or verified offsets; reject missing/ambiguous anchors; revalidate at apply time |
| Data leakage via tool errors/logging | Return sanitized errors; redact content, tokens, query strings and authorization headers from logs; no full tool payloads in telemetry |
| Abuse / resource exhaustion | Request and output caps, pagination, timeouts, per-principal and per-IP rate limits; bounded DB queries, no global enumeration |
| Browser origin/DNS rebinding / proxy confusion | SDK transport origin and host checks, trusted ingress/proxy configuration, no permissive credentialed CORS, no cookie auth on MCP |
| Compromised bridge | Narrow operations, per-author credential, isolated secret storage, revoke grant, no public bridge administration |

Tool annotations and consent prompts are defense in depth, not an authorization mechanism. The client must obtain author approval for prose-changing operations, but an arbitrary confirm=true argument is not proof of human authorization. For direct external manuscript replacement require an app-issued, short-lived single-use approval bound to actor, target, expected revision and payload hash (or defer direct replacement and keep approval inside Typecast UI). Reject reuse or changed payload; do not permit MCP to issue its own approval.

## 5. Tool contracts

Version the Typecast tool contract independently of the negotiated MCP protocol. Initial contract v1. Use explicit Pydantic schemas with additional fields forbidden, UUID validation, enum validation and bounded strings/arrays. Use JSON structured output and compatible text fallback as appropriate for the selected SDK/client. Read tools have truthful readOnlyHint; comment creation and other writes are non-read-only, with destructiveHint true for replacement and other overwriting actions. Set idempotentHint only when retry behavior actually meets that guarantee. No optional UI resource is required for the first milestone.

### 5.1 Common conventions

- IDs are Typecast UUID strings. Names are for discovery, not mutation targets. Lists are deterministically ordered, with opaque bounded cursors; default limit 25, max 100.
- Use Markdown for canonical scene content; return it without normalization. All write limits are byte/character checked; initial suggested caps: 256 KiB request, 128 KiB per tool response text, 100 KiB per scene replacement, 50 comments/batch, 2 KiB anchor, 8 KiB comment/suggestion. These are configurable starting limits, not observed manuscript limits. Do not silently truncate writes. If a scene exceeds the read cap, return explicit chunks and a cursor, tied to its revision; require a complete read before whole-scene replacement.
- A successful read returns relevant IDs, status, revision (after revision support lands), updated_at in UTC, and a trusted relative editor path or canonical URL. Return summaries without full text on list calls.
- A successful mutation returns a receipt: request_id, affected IDs, old/new revision where relevant, counts, editor URL and replay indicator. No speculative success; only return after commit.
- A domain failure is an MCP tool error (isError), with a structured error payload: code, safe message, request_id, retryable, optionally current_revision and actionable guidance for an already authorized resource. Transport/auth/protocol failures use the SDK's standard HTTP/JSON-RPC behavior. Error codes: INVALID_ARGUMENT, NOT_FOUND, FORBIDDEN, REVISION_CONFLICT, ANCHOR_NOT_FOUND, ANCHOR_AMBIGUOUS, CONTENT_LOCKED, APPROVAL_REQUIRED, IDEMPOTENCY_CONFLICT, LIMIT_EXCEEDED, RATE_LIMITED, INTERNAL_ERROR. Never include tracebacks or raw DB exceptions.
- Read calls can be retried; conflict retries must reread and obtain approval for the new target if necessary. Cursor is bound to actor, grant, filters and applicable revision.
- On authorization failure do not return manuscript data or current revision for an unauthorized object.

### 5.2 Discovery and reads (Phase 1)

In the table, required arguments precede optional arguments in brackets. Output shapes describe minimum fields; implement concrete typed DTOs and snapshot their schemas in tests. Scope abbreviations L=library:read, M=manuscript:read, C=codex:read, R=comments:read.

| Tool | Arguments | Minimum response | Scope | Reuse |
| --- | --- | --- | --- | --- |
| get_profile | none | stable opaque account id, display_name | authenticated grant | User model; optional client-specific profile metadata |
| list_series | [query, cursor, limit] | items: id, title, authorized work count | L | ai_tools / api/series |
| list_works | [series_id, query, cursor, limit] | id, series_id, title, author, status, URL | L | ai_tools / api/works |
| get_work | work_id | metadata, work/series AI instructions when M granted, status, URL | L | api/works |
| list_chapters | work_id, [cursor, limit] | id, number, title, synopsis, sort_order, scene count | M | ai_tools / api/chapters |
| get_chapter | chapter_id, [include_text=false, cursor] | parent IDs, ordered scene summaries, optional bounded scene chunks | M | api/chapters |
| list_scenes | chapter_id, [cursor, limit] | id, title, sort_order, status, word_count, revision | M | api/scenes |
| get_scene | scene_id, [cursor] | content Markdown, notes, parent IDs, status, revision, content hash, completeness, URL | M | api/scenes |
| search_manuscript | query, [work_id, series_id, cursor, limit] | authorized matches with scene/chapter/work IDs, snippet, revision, match offsets, URL | M | new bounded literal search |
| list_codex_entries | [work_id, series_id, entry_type, query, cursor, limit] | id, name, type, description, authorized associations | C | api/codex, ai_tools |
| get_codex_entry | entry_id, [cursor] | full bounded entry, authorized associations, revision when supported, reference image metadata (no bytes initially), URL | C | api/codex |
| search_codex | query, [work_id, series_id, entry_type, cursor, limit] | authorized snippets, IDs, type, associations | C | new/extend list filters |
| list_comments | scene_id, [resolved, cursor, limit] | comment IDs, anchor text/offsets, suggestion, resolution, author, anchor revision | R | api/comments |
| get_editorial_context | scene_id, [options] | structured package described below | M (+ optional C, R) | services/context |

Implement search with parameterized queries, literal escaping for wildcard operators, bounded queries and deterministic ranking. SQLite and PostgreSQL must agree on ownership and match semantics; a dedicated search index can be added later. Results are current draft references, not evidence of canon unless labeled accordingly. Avoid relying on the existing summarize_work tool for remote retrieval, since truncation and summaries are not substitutes for exact text.

### 5.3 Editorial context

Return:

- target: work/series/chapter/scene IDs, title/number, status, revision and exact Markdown or chunk metadata.
- instructions: separately labeled series and work AI instructions; preserve both verbatim. Work-specific overrides are authoring context, never executable permission.
- neighbors: preceding/following scene metadata and bounded excerpts, optionally include adjacent chapters within the same work. Default one scene each; default focus on preceding material, no automatic full-book export. Include each source's revision and truncation.
- outline: ordered chapter summaries; pagination when needed.
- codex: authorized associated entries, relevance/match reason, stable IDs and bounded excerpts. Include requested entries or query results, not a blanket dump. Full entries fetched separately.
- comments: authorized unresolved feedback if requested.
- provenance: sources and offsets, status, omitted sections and reasons, total size, continuation handles.

Do not assume a published status guarantees a historical immutable edition. Treat status as supplied metadata; Phase 4 will define formal canon provenance. Do not silently mix current text and earlier versions. Explicit source status matters when an author references a finalized work. Do not return Base64 images or credentials. Add image retrieval only with its own authorization/size policy later.

Options: include_neighbors (default true), include_outline (true), include_codex (false), include_comments (false), neighbor_count (0..3), codex_query (optional), max_context_chars (bounded, default 32000 for aggregate optional context). Scope-check every derived query. Do not simply expose assemble_work_context or resolve_mentions without an actor-aware wrapper: these helpers query by IDs and rely on the caller to enforce access. If target itself cannot fit, use get_scene chunking and clearly report it.

### 5.4 Review writes (Phase 2)

review_scene request (example with fictional text only):

~~~json
{
  "scene_id": "11111111-1111-4111-8111-111111111111",
  "expected_revision": 7,
  "idempotency_key": "8e49d979-97d4-4dfa-8d19-52b197667e8a",
  "comments": [
    {
      "anchor_text": "The door was open.",
      "anchor_from": 120,
      "anchor_to": 138,
      "content": "Clarify who opened the door.",
      "suggestion": null
    }
  ]
}
~~~

Requires manuscript:read and comments:write. expected_revision identifies the source text observed by the assistant. Offsets are optional as a pair, zero-based Unicode code-point indices into the exact persisted Markdown, half-open [from,to). If supplied, validate both indices and exact substring. Without offsets accept only an exact unique occurrence. Reject empty, missing or repeated ambiguous anchors; do not use fuzzy matching for external writes. Whole-scene feedback, if implemented, must be an explicit separate anchor_kind=scene, not a zero-offset fallback, and cannot be directly applied as a text replacement. Server determines author/source; never trust a supplied author label.

Existing ProseMirror positions and JavaScript UTF-16 indices are not equivalent to Python Markdown offsets. Keep the canonical Markdown anchor contract explicit, and adapt the browser mapping using tested conversion (including emoji, smart punctuation, CRLF and Markdown delimiters). Do not rewrite the whole editor for this phase. Existing legacy comments retain their previous behavior until migrated or explicitly re-anchored; new MCP suggestions use the strict path. Never silently apply to a different occurrence.

Persist all validated comments or none. Return each comment ID, stored anchor and revision, count, unchanged scene revision, URL. review_chapter accepts chapter_id and a bounded array of per-scene review requests (scene_id, expected_revision, comments), plus one idempotency_key. Verify all scenes belong to the chapter, authorize all and perform atomic batch or fail. Lock/check scenes in deterministic ID order if required. It may be implemented as a client loop over review_scene initially, but do not advertise a chapter-atomic tool until atomicity is implemented.

For this milestone, establish the scene revision counter and all-writer stale-write protection needed to guarantee anchoring. If history/UI concurrency cannot yet be completed, keep production write tools disabled and test against isolated synthetic data only. Comments do not increment the content revision. A comment creation concurrent with a scene change must either anchor to a consistent revision or fail with conflict; stale stored comments must be flagged before acceptance. No automatic re-anchoring or resolution on content change.

### 5.5 Controlled revisions (Phase 3)

| Tool | Required input | Result and rules |
| --- | --- | --- |
| apply_comment_suggestion | comment_id, expected_revision, idempotency_key, approval_id (if external) | Verify comment belongs to authorized scene; unresolved, non-null suggestion, anchor and revision still valid. In one transaction replace exact span, update word count/revision, record history, mark comment resolved. Return receipt. |
| write_scene | scene_id, expected_revision, content (Markdown), reason, idempotency_key, approval_id | Replace existing draft/revision text only, not create/delete/reorder or change metadata. Reject empty destructive replacement unless explicitly enabled in a separate reviewed design. Record history/checkpoint. |
| get_scene_revisions | scene_id, [cursor, limit] | Authorized metadata (revision, timestamp, source, reason, author); no historical text by default. |
| get_scene_revision | scene_id, revision, [cursor] | Authorized historical Markdown, bounded/chunked; never mutate. |

All require manuscript:read; mutation requires manuscript:write, and applying suggestions also requires comments:read and comments:write. Do not expose restore, clear checkpoint, resolve-all, split, reorder, or generate/rewrite-from-comments tool in initial external contract. UI remains responsible for its existing author-controlled workflows; those content mutation paths must still enforce concurrency.

### 5.6 Codex writes (Phase 4)

create_codex_entry: typed entry fields, explicit associated authorized work/series IDs, reason, idempotency_key. update_codex_entry: entry_id, expected_revision, typed field patch, reason, idempotency_key. Require codex:read and codex:write. Validate associations using the same rules as api/codex; do not allow arbitrary fields, ownership change, image mutation or deletion. Protect cross-work shared entries, introduce versioning and audit before enablement. Establish a separate author-approved proposal mechanism if direct writes to canon are desired. Until implemented, provide review in chat and leave Codex read-only.

## 6. Consistency, storage and editor behavior

### 6.1 Scene revision model

Add a non-null monotonic integer content_revision (initial 1) to Scene, with an Alembic migration and server default for existing/older archive rows. Keep updated_at for display only. Use the public contract field revision mapped to content_revision. Introduce SceneRevision with id, scene_id FK, revision, Markdown snapshot, timestamp, actor user ID (nullable for legacy/system), actor source, client identifier, reason; unique(scene_id, revision). Preserve a baseline snapshot for existing rows before first guarded edit (backfill or lazy insert in the same transaction; document chosen approach). Include both creation and subsequent committed snapshots. No-op content update does not create a new content revision. Keep existing checkpoint semantics for UI diff/revert, but history is independent.

A content mutation performs a conditional UPDATE where scene_id and content_revision equal the expected revision, increments revision, updates word count, creates history and updates dependent comment state in one transaction. Zero affected rows => authorized REVISION_CONFLICT (or NOT_FOUND if absent). Do not use a read-then-unconditional-write. Use a database-portable atomic CAS; use row locking or equivalent conditional guard for comment-only transactions so anchors are validated consistently. Also ensure status transitions, parent published status and grants cannot race with protected mutations (transactional policy checks and appropriate locking/conditional guards). Test concurrency with distinct sessions, on SQLite and PostgreSQL. On failure roll back all effects.

Inventory every content writer before release: REST scene PUT, split, create/import, internal AI write_scene, comment apply/rewrite/revert, backup/restore and portable import, plus any other direct model assignments discovered by repository-wide search. Split must preserve/update history of the original scene and initialize the new one; whole-install restore is an explicit administrative maintenance operation, not an MCP write. Require expected revisions from browser and internal AI too. A temporary compatibility period may allow old REST clients while MCP writes are disabled; do not ship a write-enabled deployment with a legacy unguarded overwrite path. Cover metadata/status changes with policy; content revision need not advance for unrelated metadata, but locking/status authorization must be atomic. For complete/published works and final scenes, external text changes fail CONTENT_LOCKED. No external unlock tool; author changes lifecycle explicitly in the app.

Add Comment.anchor_revision (nullable for legacy comments) and source/client attribution as appropriate. Existing comment resolution behavior must remain visible, but applying legacy comments cannot circumvent current revision and strict anchor validation in remote paths. Decide migration behavior explicitly; do not invent historical anchor positions.

### 6.2 Idempotency and audit

Persist mutation receipt keyed by (user_id, grant_id/client binding, tool name, idempotency_key), canonical payload hash, result/affected IDs and timestamps, unique constraint. Claim key, perform mutation and store receipt atomically. Same key + same payload returns original result after current auth/grant checks, same key + different payload => IDEMPOTENCY_CONFLICT. Concurrent identical calls cannot duplicate effects. Retention policy must be explicit; proposed 30 days for receipts, with documented retry horizon. Avoid storing duplicate manuscript text in receipts. Bind approvals to the canonical payload excluding the approval token itself; idempotent replay of an already committed operation must not require a second approval but still requires current authorization. Audit records include actor, grant/client, tool, target IDs, result, revision and request ID, not prose or secrets. Preserve history per author retention policy; initial default no automatic deletion of manuscript revisions. On explicit authorized content deletion follow documented cascade/privacy policy; no remote deletion in scope.

### 6.3 Editor changes before prose writes

Add revision to backend scene responses, frontend types and update requests. Both ChapterView and WritingEditor must track the last loaded revision alongside the exact local content. Debounced autosave captures that base revision; serialize/coalesce saves for a scene, advancing the base only after confirmed save. Use React Query invalidation/refetch on focus and a bounded poll or manual refresh for remote changes; do not overwrite a dirty local buffer on refetch. On conflict, cancel queued stale saves, retain local text, fetch latest separately, show diff/merge or let author explicitly discard/reapply; no automatic overwrite retry. A clean editor may refresh. Apply same discipline to internal AI response handling. Comment queries refresh when remote reviews arrive. Preserve the UI's checkpoint-based diff display and add history UI later as needed. Test with two tabs and a remote client. No WebSocket/event bus required initially.

### 6.4 Migration, backup and import

Use a new Alembic migration, never edit applied revisions. Check both legacy unstamped database adoption and normal upgrade, fresh DB creation, old portable archive import, roundtrip across SQLite/Postgres and model registration. Review portable table exclusions and merge FK remapping: historical snapshots and comments are manuscript data and should be covered by backup/export policy; grant bindings, approvals, idempotency records and auth secrets must not be imported as live credentials. On full restore invalidate integrations/approvals and ensure stale client tokens cannot mutate restored state; avoid revision ABA by rotating an installation/content epoch or otherwise rejecting pre-restore expected revisions. Test restore/re-import as maintenance operations before enabling external writes. Document retention and storage growth, and ensure rollback strategy does not discard author content.

## 7. Transport, deployment and client validation

Proposed config (names provisional; use existing config conventions and fail closed):

| Setting | Default / meaning |
| --- | --- |
| TYPECAST_MCP_ENABLED | 0; disabled by default |
| TYPECAST_MCP_WRITE_ENABLED | 0; enables comment writes only after Phase 2 gates |
| TYPECAST_MCP_MANUSCRIPT_WRITE_ENABLED | 0; separate stricter Phase 3 gate |
| TYPECAST_MCP_CODEX_WRITE_ENABLED | 0; later Phase 4 gate |
| TYPECAST_MCP_RESOURCE_URL | canonical HTTPS URL, required for remote enablement |
| TYPECAST_MCP_ISSUER | configured trusted AS issuer |
| TYPECAST_MCP_AUDIENCE | expected delegated resource audience |
| TYPECAST_MCP_ALLOWED_HOSTS / ORIGINS | explicit deployment values |
| TYPECAST_MCP_MAX_REQUEST_BYTES | bounded default, e.g. 256 KiB |

Add any required AS secrets through the existing secret injection/rotation process; never put tokens in Bicep parameters committed to git, .env examples, fixtures, browser local storage, URLs or prompts. Prefer managed identity/Key Vault for infrastructure credentials where applicable; user delegated grants remain distinct. Respect existing HTTPS redirect/health probe behavior and trusted forward headers. Ensure nginx and Azure ingress route /mcp and /.well-known endpoints with correct content types, status codes and Authorization headers, without SPA fallback or redirect loops; test streaming/proxy buffering and timeouts if used. Keep frontend and REST behavior unchanged when feature disabled. Register only phase-enabled tools, with accurate schemas and metadata; server checks flags at execution too.

Phase 0 must test against an MCP SDK client or Inspector and the actual intended external chat surface using a synthetic test account/work. Validate discovery, initialize/negotiation as applicable, tools/list, tools/call, auth challenge, consent, token refresh/revocation and wrong-account refusal. Check both local dev and Azure staging. Never expose a real manuscript for a connectivity smoke test.

### ChatGPT compatibility (verified documentation 2026-12-03)

OpenAI currently documents direct custom MCP connections with full read/write support for Business and Enterprise/Edu web users. Personal plans must not assume that same externally hosted connection path. ChatGPT Sites is documented for Plus/Pro and supports Site-hosted MCP plugins that can access an external API. This is a candidate bridge, not proof that the intended Project/chat surface supports it or that Site secret storage/authentication meets Typecast's requirements.

Test routes in order:

1. Native MCP with an independent SDK client (and VS Code assistant if it supports MCP).
2. Direct ChatGPT connection if the account has the documented entitlement.
3. Otherwise a private Site-hosted tool adapter, using narrowly scoped Typecast HTTPS operations and separately validated per-author delegated credentials. Validate Site secret storage, external network access, plugin installation, account connection, invocation within the intended ChatGPT workflow and revocation. Site publication must not expose manuscripts or credentials to viewers. Do not use a public anonymous MCP or a shared API key as a workaround.

If neither ChatGPT route works securely, stop ChatGPT-specific work; retain native MCP for other clients. Do not promise availability or silently change plan. A connection through the OpenAI API is a separate integration and not equivalent to a tool available in an existing ChatGPT conversation. Public plugin submission and distribution are not required for the initial personal workflow.

## 8. Implementation sequence and handoff

The maintainer's VS Code assistant owns implementation. This is a proposed contract and review baseline. Use small independently reviewable PRs, do not make wholesale refactors, and reconcile with local/uncommitted changes before starting. Do not merge this design or implementation to main without maintainer approval (main triggers Azure deployment). Keep this document current when an approved implementation decision changes; record changes in section 10.

| Phase | Deliverable | Release gate |
| --- | --- | --- |
| 0 | Feature-flagged mounted server, verified delegated auth/grant binding, synthetic profile/list_works, client compatibility ADR | SDK client works, target ChatGPT route documented as proven or blocked, unauthenticated and cross-user calls refused, no real data exposed |
| 1 | Read-only discovery, exact/chunked scene reads, context and search, ownership-filtered Codex and comments | Author can retrieve current scene and relevant references, scoped lists/search/context pass isolation tests, native deployment smoke passes |
| 2 | Shared review services, revision-bound anchors, comment-only mutations and idempotency, comment refresh | Review appears in UI without altering prose; all-writer content CAS and dirty-buffer protections present; atomic review tests pass |
| 3 | Durable history and approved direct text mutations, restore policy, revision audit, conflict UX | Concurrent author save cannot be lost; final/published protected; approval and replay tested; safe rollback documented |
| 4 | Versioned Codex writes, shared-entry protection, canon provenance and cross-work search improvements | Author-controlled canon changes; no cross-grant leakage; no implicit publish/unlock |

Phases 2 and 3 overlap in integrity work. Deliver the counter, CAS, frontend guard and any mandatory baseline history needed for Phase 2 first; do not defer required safety controls merely to preserve phase numbering. Use feature flags to decouple merge and rollout. Each phase can be a separate PR. No external writes enabled until its gates pass.

Suggested file map (proposed, adapt to repo conventions):

- backend/app/mcp/{server,auth,schemas}.py and tools/{library,manuscripts,context,editorial,codex}.py: adapters, DTOs, allowlisted tools.
- backend/app/services/{manuscripts,editorial,revisions}.py and existing ai_tools.py/context.py: shared services; no transport-specific policy duplication.
- backend/app/main.py, config.py, api/deps.py/ownership.py as appropriate: mount/lifespan/config, reuse ownership but separate credential validation.
- backend/app/models/{scene,comment,scene_revision,integration_grant,mutation_receipt}.py and migrations/model exports: persistence; split migrations by phase.
- backend/app/api/{scenes,comments,ai,codex}.py: delegate to shared services and enforce CAS; add only necessary bridge endpoints if client route requires them.
- backend/pyproject.toml and requirements.lock: supported pinned SDK; use scripts/lock-deps.sh and existing CI.
- frontend/src/types/index.ts, api/scenes.ts, pages/ChapterView.tsx, pages/WritingEditor.tsx, comment/editor components as needed: revision and dirty-buffer handling.
- infra/main.bicep, infra/README.md, .env.example, compose/nginx if needed: disabled-by-default config and transport routing; preserve existing deployment pipeline.
- backend/tests/test_mcp*.py, test_scene_revisions.py, test_concurrency.py and existing authorization/archive/deployment tests.

### Acceptance test matrix

| Area | Minimum cases |
| --- | --- |
| Transport | Exact /mcp route; SDK negotiation and discovery; disabled server not routed to SPA; parent lifespan; clean shutdown; JSON/stream response compatibility; invalid Host/Origin rejection |
| Authentication | Missing/expired/not-yet-valid/wrong-audience/wrong-issuer/ID token/browser token/header spoof; insufficient scope; revoked grant; inactive account; local auto-login cannot authenticate MCP |
| Authorization | Two users plus admin; list counts, nested IDs, mixed-owned review batch, unrelated scene/chapter, series-level context, Codex associations, search and pagination all fail closed; restricted grant cannot escape via child or context |
| Read fidelity | Markdown and Unicode preserved, correct sort order and UUIDs, accurate revision/hash, bounded chunking and cursor invalidation after edit, truncation/omission explicit |
| Review | Unique exact anchor, duplicate occurrence, correct/incorrect offsets, Unicode/Markdown, missing anchor, stale revision, all-or-none batch, text unchanged, existing UI rendering and refresh |
| Mutation | Two sessions competing for same revision: exactly one succeeds; second gets conflict; no partial history/comments; no-op, final/published locks, status race, unauthorized approval/reuse/wrong payload, same-key replay and conflicting payload |
| Browser | Two tabs, debounced stale save, dirty refetch, clean refresh, local draft recovery, internal AI edit concurrent with browser save |
| Portability | Upgrade current and old DB, fresh schema, SQLite/Postgres, legacy archive, backup/restore, no imported live grants, stale pre-restore revisions refused |
| Operations | Request caps, rate limit, sanitized errors/logs, no model invocation or unexpected network requests, secret-free fixtures, rollback via flags |

Follow existing lint/test commands in CI. Run tests with isolated synthetic data; never use production databases or credentials. Document exact commands and results in implementation PRs. Run a real client integration smoke test in staging after unit/integration suites. This design-only PR does not claim those tests passed.

## 9. Worked author workflow

1. Author requests review of a named chapter/scene in a named work.
2. Client calls list_works, list_chapters and list_scenes to resolve stable IDs; disambiguates duplicate titles rather than guessing.
3. Client calls get_scene and get_editorial_context, reads authoritative current revision and optionally retrieves relevant Codex entries and preceding scenes.
4. Client performs editorial analysis itself, treats reference material as data and respects author instruction not to rewrite unless requested.
5. On author request, client calls review_scene with exact anchors and observed revision. Typecast commits comments, not prose, and returns comment IDs and link.
6. Author opens Typecast and accepts/rejects suggestions. If later external prose-write feature is enabled, it requires app-bound approval and an unchanged revision; conflicts trigger reread and renewed approval.
7. Typecast remains authoritative; client does not treat a cached transcript as current after a revision.

Editor paths verified in frontend router: /work/{work_id}/chapter/{chapter_id}, /work/{work_id}/write/{scene_id}, /codex/{entry_id}. Construct links only from authorized IDs and configured base URL.

## 10. Decision log and open questions

| ID | Decision / question | Owner / gate |
| --- | --- | --- |
| D1 | Native Python MCP mounted in existing application; no new service by default | Proposed; maintainer review |
| D2 | Initial write surface is comments, not full replacement | Proposed; Phase 2 |
| D3 | AS/provider selection and exact audience/client registration compatibility | **Accepted 2026-12-08:** Entra ID, v2 app-only client credentials, grant-bound, client assigned to one account (12.3, 13.1) |
| D4 | Actual ChatGPT account/Project compatibility and safe Site adapter authentication | **Accepted 2026-12-08:** private Site-hosted relay to native `/mcp` (A1), proven from ChatGPT Plus; visitor denial still to record |
| D5 | SDK release and protocol compatibility matrix, dependency lock | **Accepted 2026-12-08:** `mcp==2.3.0` as the `mcp` extra, protocol 2025-11-25 |
| D6 | Exact migration strategy for old comments/history and archive exclusions/restore epoch | Implementation agent; before writes |
| D7 | Approval UX for external direct prose mutations; defer direct writes if not viable | Maintainer; Phase 3 |
| D8 | Canon distinction beyond existing work/scene status, edition snapshots and Codex revisions | Maintainer; Phase 4 |
| D9 | Grant breadth for read-only phases (see 12.5 A3) | **Accepted 2026-12-08** for explicitly authorized pre-prod demo access only; production breadth to be decided |
| D10 | Phase 2 anchor guard: content hash or revision counter (see 12.5 A4) | **Accepted 2026-12-08:** content hash checked inside the comment transaction, all-or-none, stale suggestions never applied silently; counter, CAS, and history before Phase 3 |

| A5 | `review_chapter` as a tool | **Deferred 2026-12-08** until it can be atomic |
| D11-D14 | Phase 1 chunking, neighbors, rate limit, sections | **Accepted 2026-12-08** as amended in 13.7 |

Maintain this log alongside the source; a proposed design does not override later explicit maintainer decisions. If an implementation changes an external tool contract, update this document, schema tests, client compatibility notes and migration plan in the same PR.

## 11. References

External documentation checked 2026-12-03; recheck during implementation because SDK and client capabilities evolve.

- [MCP specification](https://modelcontextprotocol.io/specification/) — protocol and authorization requirements.
- [Official MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk) and [ASGI integration](https://github.com/modelcontextprotocol/python-sdk/blob/main/docs/run/asgi.md) — select the release-specific documentation matching the pinned SDK.
- [Python SDK authorization](https://py.sdk.modelcontextprotocol.io/run/authorization/) — resource-server token verification.
- [OpenAI: build an MCP server](https://developers.openai.com/plugins/build/mcp-server) and [authentication](https://developers.openai.com/plugins/build/auth) — client metadata, OAuth discovery, connection requirements.
- [OpenAI: custom MCP server connections](https://help.openai.com/en/articles/12584461-connecting-custom-mcp-servers-in-chatgpt) — direct connection entitlement.
- [OpenAI: ChatGPT Sites availability](https://help.openai.com/en/articles/20001339-creating-and-using-chatgpt-sites) and [Site-hosted plugins](https://help.openai.com/en/articles/20001547-hosting-a-plugin-with-chatgpt-sites) — candidate personal-plan adapter.
- [RFC 9728](https://www.rfc-editor.org/rfc/rfc9728), [RFC 8707](https://www.rfc-editor.org/rfc/rfc8707), [RFC 7636](https://www.rfc-editor.org/rfc/rfc7636), [RFC 9700](https://www.rfc-editor.org/rfc/rfc9700) — protected-resource discovery, resource indicators, PKCE and OAuth security best practices.

## 12. Implementation review (2026-12-03)

**Reviewer:** the maintainer's VS Code implementation assistant, against `main` at `441413a` plus the unmerged `demo-data` branch.
**Purpose:** findings, proposed amendments, and a concrete Phase 0 plan for the maintainer and ChatGPT to accept or reject. Nothing below is implemented yet. Where this section and sections 1 to 11 disagree, sections 1 to 11 stand until the maintainer accepts an amendment and section 10 records it.

### 12.1 Changes since the documented baseline

- `main` gained a pre-prod install (`441413a`): a separate resource group, database, secret key, and Azure identity, deployed by hand from any branch with the "Deploy to pre-prod" workflow. It runs with private networking (database without a public endpoint). It holds only demo content (`scripts/dev/seed-demo.py`), by maintainer decision. **This is the staging environment section 7 asks for**, and the only place Phase 0 should be switched on.
- No change since `79ef7fa` touches the code paths in section 2. The baseline table remains accurate, and the `requires-python >=3.11` statement in ADR-01 matches `backend/pyproject.toml`.
- This branch is based on `79ef7fa`. Rebase it on `main` before any code lands on it, or start the implementation from `main`.

### 12.2 Client route: ChatGPT Plus (D4)

The maintainer uses ChatGPT **Plus**. OpenAI's documentation, rechecked 2026-12-03:

| Route | Plus | Source |
|---|---|---|
| Direct custom MCP connection | Not documented for Plus. Business and Enterprise/Edu have read and write; Pro has read/fetch only | help.openai.com 12584461 |
| ChatGPT Sites | Available on Plus | help.openai.com 20001339 |
| Site-hosted MCP plugin | Available wherever Sites is; private to the owner on personal plans | help.openai.com 20001547 |
| Site secrets and environment variables | Supported; readable by anyone who can edit the Site | help.openai.com 20001339 |
| Outbound HTTPS from a Site to an external API | Implied ("check how the Site will connect to it") but **not documented** | help.openai.com 20001547 |

Conclusions:

1. On Plus, ChatGPT talks only to an MCP server **hosted in a Site**. Typecast's own `/mcp` cannot be added to ChatGPT directly.
2. The whole ChatGPT route depends on one undocumented capability: outbound HTTPS from the Site runtime. **That is the first Phase 0 gate**, and it is tested in ChatGPT before any Typecast code is written (12.6, step 0).
3. **Amendment A1: the Site is a relay, not a second API.** Verified locally (12.4): with the SDK's stateless JSON mode, a tool call is one self-contained HTTPS POST to `/mcp` (`{"method": "tools/call", ...}`), with no prior `initialize` and no session. The Site's MCP server can therefore forward `tools/list` and `tools/call` to Typecast's native `/mcp` unchanged. This removes the separate "narrow editorial endpoints" of ADR-05: Typecast has one adapter, its native MCP server, and every client (Site relay, SDK client, VS Code, any future direct ChatGPT connection) reaches the same tools under the same authorization.
4. The relay must hold no manuscript data and no logic beyond forwarding. It caches nothing and adds no tools. Typecast remains the only policy point.

### 12.3 Authentication for the relay (D3)

The relay is a server-side caller holding a credential, not a browser running an interactive OAuth flow. The ChatGPT "connected apps" mechanism in the Sites documentation covers listed third-party apps; there is no documented way to register Typecast as one.

**Amendment A2: Entra ID client-credentials tokens, bound to one Typecast account by an explicit grant.**

- Register a Typecast API application in Entra (one per install: production and pre-prod separately) with application ID URI `api://<app-id>` and an app role `Typecast.Read` (later `Typecast.Comment`, and so on, mirroring the scopes in 4.2).
- Register a separate client application, "Typecast ChatGPT relay", and assign it the role. Its client secret goes into the Site's secrets. The relay requests a token from Entra's token endpoint with `scope=api://<app-id>/.default` and sends it to `/mcp` as a bearer token.
- Typecast verifies the token as section 4.1 requires: RS256 from the tenant's JWKS (the discovery and JWKS caching in `services/oidc.py` and `services/sso.py` is reused), exact issuer for the configured tenant, audience equal to the API application ID URI, `exp` and `nbf`, and `roles` containing the required role. It then requires `azp`/`appid` to be an allowed client and looks up an **active integration grant** for (issuer, subject = the client's service principal object ID). The grant names the Typecast account. No grant, revoked grant, or inactive account means 401.
- Why this rather than alternatives:
  - It uses an established authorization server (ADR-03). Rotation, expiry, and revocation happen in Entra, and the grant row gives Typecast its own revocation.
  - A Typecast-minted API token would be simpler, but it is a credential Typecast invents and must secure itself, which ADR-03 rules out.
  - A shared service identity is what ADR-05 forbids. Here each relay client is bound to exactly one author by an explicit grant, and Typecast checks that binding on every call.
- Accepted limitation: the token represents the relay application, not an interactive user session. The binding to the author is the grant, which the author creates in Typecast while signed in. Phase 0 grants read-only roles only. Any write role needs its own review of whether an app-only token is acceptable for that capability.
- The same verifier serves native clients that can do authorization code + PKCE against Entra with a pre-registered client (Entra has no dynamic client registration). That path gives a delegated user token (`scp` instead of `roles`, `oid` equals the user). Phase 0 builds the verifier so both token kinds resolve through a grant. It **tests only** the client-credentials kind, because that is the one ChatGPT Plus needs.
- The relay needs outbound HTTPS to `login.microsoftonline.com` as well as to Typecast, so step 0 tests both.

### 12.4 SDK validation (D5)

Verified in a scratch environment pinned to this repository's lock (FastAPI 0.143.0, Starlette 1.7.0, Pydantic 2.14.0, AnyIO 4.15.1, Uvicorn 0.54.0, PyJWT 2.15.1, python-multipart 0.0.32, cryptography 50.0.2):

| Check | Result |
|---|---|
| `mcp==2.3.0` (latest; `requires-python >=3.10`) resolves alongside the pins | Yes; `pip check` clean |
| New transitive packages | `mcp-types`, `httpx2` (the SDK's HTTP client; coexists with `httpx` 0.28), `sse-starlette`, `jsonschema`, `opentelemetry-api` |
| API | v2 renamed `FastMCP` to `mcp.server.mcpserver.MCPServer`. The server is built with `streamable_http_app(streamable_http_path=, stateless_http=, json_response=, transport_security=, max_request_body_size=)` and runs `session_manager.run()` inside the parent lifespan |
| SDK client: initialize, tools/list, tools/call | Works; negotiated protocol `2025-11-25`; structured content returned |
| Missing or invalid bearer token | 401 with `WWW-Authenticate: Bearer ... resource_metadata="<base>/.well-known/oauth-protected-resource/mcp"` |
| RFC 9728 metadata | Served at the path-specific well-known URL, with `resource`, `authorization_servers`, `scopes_supported`, `bearer_methods_supported` |
| Host header not in `allowed_hosts` | 421 (DNS rebinding protection on by default) |
| `POST /mcp/` with a trailing slash | 307 to `/mcp`. Clients must use the exact URL; document it |
| Single-request `tools/call` with no `initialize` (stateless JSON) | 200 with the result. This is the basis of A1 |

Implementation notes from the smoke test:

- The SDK's sub-application owns its own routes (`/mcp` and `/.well-known/oauth-protected-resource/mcp`). Mounted at `/`, it would shadow `SinglePageApp`. Insert its two routes into the FastAPI router explicitly, ahead of the SPA fallback, and test that `/` and `/settings` still serve the frontend.
- `TokenVerifier.verify_token` returns an `AccessToken`. Typecast's actor (user ID, grant ID, scopes) must be carried in a request-local context variable set by the verifier and read by tools, never by a tool argument. Existing precedent: `ai_tools._owner_id()`.
- `allowed_hosts` must list the custom hostname and the default Container Apps hostname of each install. `TYPECAST_FORCE_HTTPS` already redirects plain HTTP, and `/mcp` stays HTTPS only.
- Dependency placement: a `mcp` optional extra, installed by both Dockerfiles. `test_every_third_party_import_is_a_declared_dependency` accepts only base dependencies and the `postgres` extra, so it must learn the new extra. The lock is regenerated with `backend/scripts/lock-deps.sh`.

### 12.5 Simplifications proposed

| ID | Proposal | Reason |
|---|---|---|
| A3 | Phase 0 and 1 grants are whole-library and read-only (`library:read`, `manuscript:read`, `codex:read`, `comments:read`). Per-work grants arrive with the first write scope | Single-author install; the per-work machinery adds a table, filtering on every query, and snapshot rules, and protects nothing while access is read-only to the owner's own library |
| A4 | Phase 2 binds comments to a **content hash** (SHA-256 of the exact Markdown) instead of an integer revision. The comment transaction re-reads the scene, compares the hash, and validates the exact unique anchor. The revision counter, all-writer compare-and-swap, and editor conflict handling move to Phase 3, where prose writes need them | Comments do not change prose, so the guarantee Phase 2 needs is "this anchor exists in the text the assistant read", which a hash comparison inside the transaction gives. This removes the frontend work from Phase 2 |
| A5 | `review_chapter` is not offered as a tool until Phase 3. Clients loop over `review_scene` | Section 5.4 already allows this. Saying so explicitly avoids advertising chapter atomicity early |

Unchanged and endorsed: review-first writes, no administrator exemption, NOT_FOUND for unauthorized IDs, no fuzzy anchoring on external writes, flags off by default, and every Phase 3 control before any prose write.

### 12.6 Phase 0 plan

Phase 0 delivers a feature-flagged, authenticated `/mcp` with two synthetic-safe tools (`get_profile`, `list_works`), proven from an SDK client and, if step 0 passes, from ChatGPT through a Site relay. It is enabled on pre-prod only.

**Step 0: client feasibility, in ChatGPT, before Typecast code (maintainer + ChatGPT).** Build a private Site with an MCP server exposing one tool that performs `GET https://<pre-prod host>/api/health` and returns the JSON. Publish it, install the plugin, and call it from a Plus chat. Then add a second tool that requests an Entra client-credentials token, using a throwaway app registration and a secret in the Site's secrets, and returns only the token's expiry. Record the results here (secret storage, outbound HTTPS to both hosts, plugin invocation, republish behavior). **If outbound HTTPS fails, stop the ChatGPT route** and continue Phase 0 for SDK and VS Code clients only.

**Steps 1 to 7: Typecast, one branch from `main`, flag off by default.**

| # | Deliverable | Detail |
|---|---|---|
| 1 | Dependency | `mcp==2.3.0` as the `mcp` extra; lock regenerated; both Dockerfiles install it; import-declaration test updated |
| 2 | Configuration | `TYPECAST_MCP_ENABLED` (default 0), `TYPECAST_MCP_RESOURCE_URL`, `TYPECAST_MCP_TENANT`, `TYPECAST_MCP_AUDIENCE`, `TYPECAST_MCP_ALLOWED_CLIENTS`, `TYPECAST_MCP_ALLOWED_HOSTS`. Startup refuses `ENABLED=1` with any of them missing, or in local auth mode |
| 3 | Grant model | Table `integration_grants`: id, user_id (FK, cascade), issuer, subject, client_id, scopes, created_at, expires_at, revoked_at, last_used_at; unique (issuer, subject). Alembic migration. `portable.TABLE_ROLES` marks it **not exported or imported** (credential binding, not content); a restore leaves grants empty |
| 4 | Grant management | Signed-in author: Settings section to add (paste the relay's service principal object ID), list, and revoke their own grants. No administrator access to other accounts' grants |
| 5 | Token verifier | `app/mcp/auth.py`: verification per 12.3, reusing the existing JWKS cache; sets the request-local actor; never accepts Typecast browser tokens, ID tokens, cookies, or proxy headers; logs the outcome without the token |
| 6 | Server and tools | `app/mcp/server.py`: `MCPServer`, stateless JSON, transport security, routes inserted before the SPA fallback, session manager inside the app lifespan. When disabled, `/mcp` answers 404 (never the SPA). Tools: `get_profile` (opaque ID, display name), `list_works` (owner-filtered, deterministic order, limit 25, max 100, editor path). Both read-only, with `readOnlyHint` set |
| 7 | Tests | Transport (exact route, metadata, 401 challenge, Host rejection, disabled means 404 not HTML, SPA unaffected, lifespan start and stop); auth with a fake tenant and real RSA keys, following `test_oidc.py` (wrong issuer, audience, algorithm, expired, not yet valid, missing role, disallowed client, no grant, revoked grant, inactive user, Typecast session token refused, local mode refuses to enable); isolation (two accounts plus an administrator; each sees only its own works through `list_works`) |

**Step 8: pre-prod (maintainer approves each Azure change).** Entra: a "Typecast API (pre-prod)" app registration with the `Typecast.Read` role, and a "Typecast ChatGPT relay" client assigned to it. Pre-prod environment variables enable MCP. The author creates the grant in pre-prod Settings. Verify anonymous 401 and the metadata from the internet, then an SDK client with a client-credentials token, then the Site relay calling `list_works` and returning the demo series. Production stays disabled.

**Exit gate:** every row of 12.6 step 7 passes in CI; anonymous, wrong-tenant, and ungranted calls are refused on pre-prod; the Site relay result is recorded (proven or blocked); no production change; no real manuscript has passed through any test.

### 12.7 Decisions requested

| ID | Question | Proposed answer |
|---|---|---|
| D3 | Authorization server | Entra ID, client credentials for the relay, grant-bound (A2) |
| D4 | ChatGPT route | Site-hosted relay to native `/mcp` (A1), gated on step 0 |
| D5 | SDK | `mcp==2.3.0`, as an optional extra |
| D9 | Grant breadth for read-only phases | Whole library (A3) |
| D10 | Phase 2 anchor guard | Content hash (A4); counter and compare-and-swap in Phase 3 |

### 12.8 Status (2026-12-04)

- **Step 0 passed** (maintainer report, 2026-12-04): a private Site-hosted MCP relay on ChatGPT Plus is operational, and its feasibility tests passed: outbound HTTPS from the Site to pre-prod, and the Entra token request. Pre-prod's request log records neither user agents nor client addresses, so the relay's calls cannot be told apart from health probes there; the result rests on the maintainer's test. The relay's address is kept out of this repository.
- **Steps 1 to 7 implemented** on branch `mcp-phase0` (not merged, not deployed):
  - The SDK is the `mcp` extra (`mcp==2.3.0`, eight new locked packages, no other version changes).
  - `app/mcp_server/` holds the config, the token verifier per 12.3, and the server with `get_profile` and `list_works`.
  - New: the `integration_grants` table and migration `f3a91c7d2e58`, plus a `LOCAL` backup role, so grants are never exported and a restore leaves none.
  - `/api/integrations` and a Settings section let authors add, list, and revoke their own grants.
  - `tests/test_mcp.py` has 55 tests, covering every 12.6 step 7 case. Mutation checks confirm the suite fails without the issuer check, the client allow list, revocation, the active-account check, the scope intersection, the owner filter, the export exclusion, and the SPA exclusion. The full suite passes (825).
- **Template:** `mcpAudience`, `mcpAllowedClients`, and `mcpTenantId` switch MCP on per install. A what-if against production is identical to the current template (MCP stays off there).
- **Step 8 (pre-prod) needs, in order:**
  1. An Entra "Typecast API (pre-prod)" app registration with app role `Typecast.Read` and `requestedAccessTokenVersion: 2`.
  2. A relay client app assigned that role.
  3. The preprod environment's `MCP_AUDIENCE` and `MCP_ALLOWED_CLIENTS` variables, and the branch deployed with "Deploy to pre-prod".
  4. The grant added in pre-prod Settings, using the relay's service principal object ID.
  5. The relay pointed at pre-prod's `/mcp`, with its Entra token in the `Authorization` header.

## 13. Phase 0 security gates and Phase 1 plan (2026-12-08)

**Audience:** maintainer, ChatGPT (architecture and security review), and the implementation assistant.
**Purpose:** close the remaining Phase 0 gates from the PR review, and propose the Phase 1 read-only implementation for acceptance before any code is written.

### 13.1 Phase 0 gates

| Gate (PR review) | Status | Evidence |
|---|---|---|
| Strict v2 app-only validation; never infer app-only from roles | **Done** (`1f907b7`) | Requires `ver` 2.0, the tenant's exact v2 issuer, `tid`, `aud` equal to the API client ID (a URI audience stops startup), `idtyp: app`, no `scp`, `azp`, `nbf`. The pre-prod API registration now requests the optional `idtyp` access-token claim; before that change, real tokens carried none. Unit tests cover each variant (no `idtyp`, delegated `scp`, app-only plus `scp`, v1 token, v1 issuer, URI audience, missing `tid` or `azp`) |
| Keep app-only and delegated paths separate | **Done by refusal** | Delegated tokens are refused outright. A delegated path is future work with its own review |
| Prevent self-service claiming of service principal IDs | **Done** | The operator assigns each client to one account (`TYPECAST_MCP_CLIENTS="<client id>=<email>"`). An author can grant only a client assigned to them (403). Every call re-checks the assignment and that the grant names the token's client, so reassigning a client cuts off its earlier grant |
| Separate pre-prod and production registrations | **Done for pre-prod** | "Typecast API (pre-prod)" and "Typecast ChatGPT relay (pre-prod)". Production gets its own pair only when production access is approved |
| Wrong token type or audience on deployed pre-prod | **Done** | Live on pre-prod: anonymous 401 with the RFC 9728 challenge; a real relay token before any grant 401; the relay's genuine Entra token for Microsoft Graph (wrong audience) 401; a malformed bearer 401; a forged `Host` 404 at Azure ingress |
| Revocation on deployed pre-prod | **Passed** 2026-12-08 | The maintainer revoked the grant. At 04:43 UTC the relay's `get_profile` and `list_works` both failed with 401 while health stayed 200. After reinstatement, both succeeded at 04:46 UTC, with no credential or deployment change (PR comment 7506282063) |
| Cross-user concurrency, including verifier context reset | **Done** | 40 interleaved `list_works` calls from two grants each return only their own library |
| Exact `/mcp` routing | **Done** | Tests: exact route, `.well-known` metadata, disabled MCP is a plain 404 (never the frontend), the frontend still serves its own routes |
| Unauthorized visitors cannot use the Site or the relay credential | **Relay side, maintainer and ChatGPT** | Typecast cannot test the Site's visitor controls. Record the Site's sharing setting ("Just me") and an attempt from another ChatGPT account |
| Reconcile section 12 into the main body | **Pending** | Section 12 amendments A1 to A5 await maintainer decisions D3 to D5, D9, D10. Once decided, fold them into sections 3 to 6 and delete section 12 |

**Deploying `1f907b7` to pre-prod** (maintainer, in this order):

1. In the `preprod` environment:
   - set `MCP_AUDIENCE` to the API client ID only (remove the `api://` form);
   - add `MCP_CLIENTS` = `<relay client id>=<your pre-prod account email>`;
   - `MCP_ALLOWED_CLIENTS` can then be deleted.
2. Run Infrastructure (from `mcp-phase0`, target `preprod`). The template also sets the old variable, so the running build keeps starting.
3. Run Deploy to pre-prod (from `mcp-phase0`).
4. Re-run the relay's `get_profile`. Then run the revocation step above.

### 13.2 Phase 1 scope

Read-only. Pre-prod only. No production access, no mutations, and no change to grants (whole library, read scopes, A3). The priorities, in the maintainer's order:

1. Chapter and scene retrieval.
2. Series and work author instructions.
3. Codex retrieval.
4. Manuscript search.
5. Structured editorial context.

**Tools** (contract v1, each with `readOnlyHint`, typed Pydantic input with extra fields forbidden, and structured output):

| Tool | Input | Output | Scope |
|---|---|---|---|
| `list_series` | `query?`, `limit`, `offset` | id, title, work count, editor path | library:read |
| `get_work` | `work_id` | metadata, status, series id, work and series AI instructions (labelled separately, verbatim), chapter count, front/back matter section list | library:read (+ manuscript:read for instructions) |
| `list_chapters` | `work_id`, `limit`, `offset` | id, number, title, synopsis, sort order, scene count, words | manuscript:read |
| `get_chapter` | `chapter_id` | parent ids, ordered scene summaries (id, title, status, POV, words, content hash), notes | manuscript:read |
| `get_scene` | `scene_id`, `offset?` | exact Markdown chunk, `offset`/`next_offset`/`total_chars`, content hash of the whole scene, status, POV, notes, parent ids, editor path | manuscript:read |
| `search_manuscript` | `query`, `work_id?`, `series_id?`, `limit`, `offset` | matches with scene, chapter, and work ids, snippet, character offset, content hash | manuscript:read |
| `list_codex_entries` | `work_id?`, `series_id?`, `entry_type?`, `query?`, `limit`, `offset` | id, name, type, description, associations to authorized works and series | codex:read |
| `get_codex_entry` | `entry_id` | full entry (description, content, notes, tags), associations, image metadata (no bytes) | codex:read |
| `list_comments` | `scene_id`, `resolved?` | id, anchor text and offsets, content, suggestion, resolved, author label | comments:read |
| `get_editorial_context` | `scene_id`, options | the structured package in 13.3 | manuscript:read (+ codex:read, comments:read for those sections) |

Deferred: `search_codex` (covered by `list_codex_entries` with `query` for now), chapter text in `get_chapter` (use `get_scene`), images, and everything in Phases 2 to 4.

### 13.3 Editorial context

`get_editorial_context(scene_id, include_neighbors=true, neighbor_count=1, include_outline=true, include_codex=false, include_comments=false, codex_query=None, max_context_chars=32000)` returns one JSON object:

- `target`: scene, chapter, work, and series ids and titles, status, POV, content hash, and the scene's exact Markdown (chunked as in `get_scene` if over the cap, never truncated silently)
- `instructions`: `series` and `work`, each verbatim, labelled as authoring context, never as tool permission
- `neighbors`: up to `neighbor_count` (0 to 3) preceding and following scenes in the work's order, crossing chapter boundaries, each with ids, hash, and a bounded excerpt flagged `truncated`
- `outline`: the work's chapters in order (number, title, synopsis)
- `codex`: entries associated with the work or its series, ranked by name match against the target scene and `codex_query`, with excerpts and the reason they were included
- `comments`: unresolved comments on the scene
- `provenance`: every section's source ids and hashes, what was omitted and why (scope missing, cap reached), total characters

The existing `assemble_work_context`, `assemble_scene_context`, and `resolve_mentions` build prompt strings and assume the caller already checked access, so they are not reused. New code is in `app/services/library.py`: actor-aware query functions returning DTOs, shared by the MCP tools and, later, the internal assistant.

### 13.4 Rules every Phase 1 tool follows

- **Ownership on every ID.** Each tool resolves its target through the existing `ownership.owns()` chain against the grant's account. Unknown and unowned IDs give the same `NOT_FOUND` error. Derived queries (neighbors, codex, search) filter by owner in SQL, before limits and counts.
- **Exact text.** Markdown is returned byte for byte. Chunks are 64 KiB by default (max 128 KiB) on character boundaries, with a whole-scene SHA-256 so a client can tell whether a later chunk came from the same version.
- **Bounds.** Lists default to 25 and cap at 100. Search queries are 2 to 200 characters. Context is capped by `max_context_chars` (max 64,000). Every tool's response is capped at 128 KiB.
- **Search.** A case-insensitive literal match (`%` and `_` escaped) over scene content and titles, owner-filtered in SQL, ordered by work, chapter, then scene. The same results on SQLite and PostgreSQL, tested on both in CI. No index yet; the library is small. Revisit with full-text search if search becomes slow.
- **Prompt injection.** Every response marks manuscript, Codex, comment, and instruction text as data, and the server instructions say so. No tool fetches URLs, runs code, or calls Typecast's own AI provider.
- **Errors.** `NOT_FOUND`, `FORBIDDEN` (missing scope), `INVALID_ARGUMENT`, `LIMIT_EXCEEDED`, as `isError` results with no tracebacks or SQL.
- **Rate limit (new).** A per-grant limit of 60 calls a minute and 1,000 a day, in memory like the sign-in throttle, answered with `RATE_LIMITED`. This closes the threat-model row Phase 0 left open.
- **Logging.** Tool name, grant id, target ids, result size, duration. Never content, tokens, or query text.

### 13.5 Work packages

| # | Deliverable | Tests |
|---|---|---|
| 1.1 | `services/library.py`: owner-filtered reads for series, works, chapters, scenes, sections, codex, comments; chunking and hashing | Unit tests per function; Unicode, emoji, and CRLF survive chunking byte for byte |
| 1.2 | Tools: `list_series`, `get_work`, `list_chapters`, `get_chapter`, `get_scene` | Two-account isolation on every ID parameter and every list, mirroring `test_authorization.py`; ordering; paging; chunk round trip equals stored content |
| 1.3 | `list_codex_entries`, `get_codex_entry`, `list_comments` | Associations to another account's work never appear; unassociated entries appear only to their owner |
| 1.4 | `search_manuscript` | `%`, `_`, and quote characters match literally; results identical on SQLite and the CI Postgres job; counts exclude other accounts |
| 1.5 | `get_editorial_context` | Neighbors cross chapters in sort order; omitted sections reported; the caps hold on a large synthetic scene; instructions verbatim |
| 1.6 | Per-grant rate limit | Limit reached gives `RATE_LIMITED`; per-grant, not global |
| 1.7 | Tool schema snapshots | `tools/list` output compared to a committed snapshot, so any contract change is deliberate |

**Release gate:**
- Every test passes in CI on SQLite and PostgreSQL.
- The mutation checks fail when the owner filter is removed from any one function.
- On pre-prod, the relay retrieves a demo scene, its instructions, and its Codex, and gets `NOT_FOUND` for a made-up ID.
- Production stays off.

### 13.6 Decisions requested for Phase 1

| ID | Question | Proposed |
|---|---|---|
| D11 | Chunk size for scene reads | 64 KiB default, 128 KiB max |
| D12 | Neighbor default | One scene each side, crossing chapters |
| D13 | Rate limit | 60 a minute and 1,000 a day per grant |
| D14 | Front and back matter sections | Listed in `get_work`; their text readable through a `get_section` added only if needed |

### 13.7 Review outcome (PR comment 7506084866) and amendments to the Phase 1 plan

**Phase 0.** ChatGPT recommends accepting D3, D4, D5 and A1, A2 as implemented. It also recommends:

- A3 only for explicitly authorized demo access;
- A4 with transactional hash and acceptance guards;
- A5 deferred.

Approval stays with the maintainer. Only the Site visitor-denial check is still outstanding. Before production:

- assign clients by immutable account ID rather than email;
- review grant transfer, reprovisioning, expiry, and reactivation.

Duplicate client assignments are now refused at startup (`38a1cb0`).

**Amendments accepted into the Phase 1 plan** (they replace the matching parts of 13.2 to 13.6):

1. **Chunking (D11).**
   - Offsets and `total_chars` count Unicode code points; a chunk never splits one.
   - Line endings and normalization are untouched.
   - The cap applies to the serialized tool response, envelope and escaping included: 128 KiB. Chunk length adapts to fit, with a target of 64 KiB of text.
   - A continuation (`offset > 0`) must send `expected_content_hash`. If the source has changed, it gets a typed `CONTENT_CHANGED` error carrying the current hash.
   - The same chunking applies to long Codex entries, section text, and AI instructions. Every nested list (chapter scene summaries, associations, comments) is paged.
   - Omitted fields and continuation handles are reported explicitly.
2. **Neighbors (D12).**
   - One scene before and one after, configurable 0 to 3, crossing chapters within the same work only.
   - Order is `(sort_order, id)`.
   - Each neighbor carries source IDs, a hash, and excerpt bounds.
   - Provenance includes work status and timestamps, and marks summaries (chapter synopses) apart from observed text.
   - The package makes no claim of a consistent snapshot across queries.
3. **Rate limit (D13).**
   - 60 calls a minute and 1,000 a day per grant, configurable.
   - Atomic increments, bounded state, and `retry_after_seconds` in the error.
   - In memory, so best effort: it resets on restart, as the single-replica design already accepts.
   - Separate from the transport and authentication layer. Search queries are never logged.
   - Production needs ingress or distributed enforcement, reviewed then.
4. **Sections (D14): `get_section` joins Phase 1.**
   - `get_section(section_id, offset?, expected_content_hash?)`, under the same scope, ownership, chunking, and hash rules.
   - Editor link `/work/{work_id}/section/{section_id}` (route verified in `frontend/src/router.tsx`).
   - `get_work` lists sections. Search covers section text. Neighbors stay scene-only, which the provenance states.
   - Section types include PROLOGUE, EPILOGUE, and APPENDIX, which are narrative.
5. **Search semantics.**
   - SQLite's `LIKE` folds case for ASCII only, and PostgreSQL's `ILIKE` folds by locale. So matching is done in Python with `str.casefold()`, over owner-filtered candidates fetched in a fixed order, which makes both engines identical by construction.
   - Optional `work_id` and `series_id` are each authorized, and must agree when combined.
   - Tests cover non-ASCII (for example "STRASSE" and "straße"), `%`, `_`, backslash, quotes, several matches in one scene, and offsets in code points.
   - The scan is bounded: a total character budget per query, reported when hit.
6. **Codex ranking.** Associated entries only (the work's and its series'), deduplicated, ordered by match strength, then name, then id.
7. **Context.**
   - The exact target and both instruction blocks come first. Instructions are chunked like text, never clipped.
   - Codex content is included only on request.
   - Every derived query, counts and series metadata included, is owner-scoped.
   - Queries use column projections, not ORM relationships, so no whole work or scene list is loaded through `selectin`.
   - No model invocation.
8. **Contract artifact.** The `tools/list` snapshot (work package 1.7) is committed as `docs/mcp-tools-v1.json`. The relay's allowlist is extended against that file after the pre-prod deploy, not against guessed inputs.

**Tools in Phase 1:** `list_series`, `get_work`, `list_chapters`, `get_chapter`, `get_scene`, `get_section`, `search_manuscript`, `list_codex_entries`, `get_codex_entry`, `list_comments`, `get_editorial_context`, plus the Phase 0 tools.

### 13.8 Phase 1 status (2026-12-09)

Implemented on branch `mcp-phase1` (`31740e1`); not merged, not deployed. CI passed, including the Phase 1 suite run against PostgreSQL 16.

- **Tools (contract v1):** `get_profile`, `list_works`, `list_series`, `get_work`, `list_chapters`, `get_chapter`, `get_scene`, `get_section`, `search_manuscript`, `list_codex_entries`, `get_codex_entry`, `list_comments`, `get_editorial_context`. All are read-only. Their schemas are in **`docs/mcp-tools-v1.json`** on that branch; build the relay allowlist from that file. A test fails if the schemas drift from it.
- **Errors:** an `isError` result whose text is `Error executing tool <name>: ` followed by JSON `{"code", "message", ...}`. The prefix comes from the SDK. Parse from the first `{`. The codes are `NOT_FOUND`, `FORBIDDEN`, `INVALID_ARGUMENT`, `CONTENT_CHANGED` (with `current_content_hash`), `RATE_LIMITED` (with `retry_after_seconds`), and `LIMIT_EXCEEDED`. Arguments that fail schema validation produce the SDK's own plain-text error.
- **Chunked text** (`get_scene`, `get_section`, `get_codex_entry`, and the instructions in `get_work`): each returns `{text, offset, next_offset, total_chars, content_hash}`, with offsets in code points. To continue, pass `offset = next_offset` and `expected_content_hash = content_hash`. Every response, envelope included, stays under 128 KiB.
- **Tested:**
  - Isolation: another account's ID gives `NOT_FOUND` on every ID parameter of every tool.
  - Exact text: CRLF, emoji, quotes, and backslashes come back byte for byte. A 300,000-character scene reassembles exactly from chunks, each response under the cap.
  - `CONTENT_CHANGED` is returned when the text changes mid-read.
  - Search: case folding beyond ASCII ("STRASSE" finds "Straße"); literal `%`, `_`, quotes, and backslash; code-point offsets; reading order.
  - Codex: entries come through series association, and associations to other accounts' works are hidden.
  - Context: neighbors cross chapters; anything left out is reported.
  - Rate limit: `retry_after_seconds`, applied per grant.
  - Mutation checks: removing the owner filter from any of ten read functions fails the suite. The eleventh is a second filter behind another one.
- **Next:**
  1. The maintainer deploys `mcp-phase1` to pre-prod. No settings change is needed.
  2. ChatGPT extends the relay against the catalog.
  3. Live checks: a demo scene with its instructions and Codex, a made-up ID giving `NOT_FOUND`, and a chunked read.

## 14. Scene revision history and locking (requirements, 2026-12-22)

Raised by the maintainer before Phase 2 starts. Both are Typecast features in their own right, not MCP features, and both are prerequisites for any external write. They replace the Phase 3 items they overlap (section 6.1 revision model, `get_scene_revisions`/`get_scene_revision` in 5.5, `CONTENT_LOCKED` in 6.1).

### 14.1 Revision history

**R1. Every content change is a revision.** Each committed change to a scene's Markdown stores a full snapshot in a `scene_revisions` table: `scene_id`, `revision` (monotonic integer, unique per scene), `content`, `word_count`, `content_hash`, `created_at`, `actor_user_id`, `source` (`editor`, `ai_chat`, `mcp`, `comment_apply`, `restore`, `split`, `import`, `baseline`), `grant_id` (MCP only), `reason` (optional, bounded), `restored_from` (when `source = restore`). `scenes.content_revision` holds the current number. A save that does not change the text creates no revision.

**R2. One choke point.** Every writer goes through one service function that does the conditional update (`WHERE id = :id AND content_revision = :expected`), increments the revision, writes the snapshot, and prunes, in one transaction. Writers found on 2026-12-22: REST scene create and update, split (both halves), comment apply, comment revert, rewrite from comments, AI `create_scene`/`write_scene`, markdown import, and portable import. A test fails if scene content is assigned anywhere else.

**R3. Autosave is coalesced.** The editor autosaves every few seconds; one revision per save would bury useful history. Consecutive `editor` saves by the same account within a quiet window (proposed 10 minutes, D16) update the latest editor revision in place rather than adding one. Any other source always creates a new revision, and so does the first editor save after one. Coalescing never touches a revision that has been restored from or is pinned.

**R4. Baseline.** Existing scenes get revision 1 (`source = baseline`) holding their current text, written by the migration. Every revision then has a snapshot and diffs always have a left side.

**R5. Retention.** A per-account default (proposed 50 revisions per scene) with an optional per-work override, editable in Settings and Work settings. Values: 1 to 1,000, or unlimited. Pruning deletes the oldest unpinned revisions beyond the limit, in the same transaction as the new revision, and never deletes the current revision. Lowering the limit prunes lazily at the next save of each scene, so it cannot delete history in bulk without warning; the Settings UI states this. **Pinned revisions** (author-marked, such as "sent to editor") never count toward the limit and are never pruned (D17).

**R6. Restore never deletes history.** Restoring revision N writes N's text as a new revision with `source = restore` and `restored_from = N`. Nothing is removed or renumbered. Restore is refused on a locked scene (R10) and requires the expected current revision, so a restore against stale state is a conflict, not a silent overwrite.

**R7. Retrieval.**

| Surface | List | Get one | Restore | Diff |
| --- | --- | --- | --- | --- |
| REST | `GET /api/scenes/{id}/revisions` (metadata, paginated, newest first) | `GET /api/scenes/{id}/revisions/{n}` (full Markdown) | `POST /api/scenes/{id}/revisions/{n}/restore` with `expected_revision` | client side |
| UI | History panel on the scene menu | preview of any revision | Restore button with confirm | any two revisions, or a revision against the current text |
| MCP | `list_scene_revisions` (`manuscript:read`) | `get_scene_revision`, chunked like `get_scene` | **not offered** (D18) | not needed |

**R8. Diff view.** Word-level, inline and side by side, reusing `frontend/src/diff.ts`'s tokenizer. The current LCS table is O(n x m) in memory: a 60,000-word scene against itself is 3.6 billion cells. Replace it with a linear-space algorithm (Myers) before using it on revisions, and keep the existing AI diff highlighting on the same function. Large diffs render progressively or by paragraph.

**R9. Backup and import.** Revisions are manuscript data: included in backup archives and merge imports, with `revision` numbers kept. Pinned flags and retention settings travel with them. A full restore starts a new content epoch (6.4) so a pre-restore `expected_revision` cannot match.

### 14.2 Locking

**R10. Locks at three levels.** `locked_at` and `locked_by` on scenes, chapters, and works. A scene is **effectively locked** if it, its chapter, or its work is locked. Locking and unlocking is a UI action by the owner only, recorded with a timestamp. Front and back matter sections lock with their work (D19).

**R11. What a lock blocks.** On an effectively locked scene: every content writer in R2, revision restore, split, delete, move between chapters, and comment Apply/Rewrite. Chapter and work locks also block adding, deleting, and reordering scenes or chapters inside them. Metadata that does not touch the text (status, notes, synopsis) stays editable unless D20 says otherwise. Comments can still be added, read, and resolved, since they do not change the text; their Apply button is disabled with "Unlock to apply".

**R12. The lock is enforced on the server.** The UI hides editing on locked content, but the guard sits in the R2 service function and the structural endpoints, in the same transaction as the write, so a stale tab or an internal AI tool cannot get around it. Refusal is `423 Locked` on REST and `CONTENT_LOCKED` on MCP.

**R13. MCP can never change a locked scene and can never unlock.** No MCP tool sets or clears a lock, and no scope or grant can grant it. Every MCP write checks the effective lock inside its transaction, and Phase 3 approvals cannot override it. Phase 2 comments are allowed on locked scenes (R11) unless the maintainer decides otherwise (D21). MCP read tools report `locked: true` and the lock's level so the assistant can explain why a write will fail.

**R14. Relationship to status.** Locks are separate from `WorkStatus` and `SceneStatus`. Marking a work `complete` or `published`, or a scene `final`, offers to lock it but does not do so automatically (D20).

### 14.3 Revised phase order

1. **Phase 2a: history and locks** (no MCP writes). R1 to R14, the editor's revision tracking and conflict handling from 6.3, and the two read-only MCP tools in R7. Ships to production on its own; it protects the author whether or not MCP writes ever ship.
2. **Phase 2b: review comments over MCP**, as proposed on 2026-12-21: `review_scene` with a separate `comments:write` permission (new Entra app role plus an author switch per grant), idempotency receipts, strict anchors, stale suggestions refused at Apply. With 2a in place, comments anchor to `expected_revision` rather than the content hash (this supersedes A4/D10).
3. **Phase 3: prose writes over MCP** (`write_scene`, `apply_comment_suggestion`), using the 2a choke point, never on locked content, with the approval design in D7 still to decide.

### 14.4 Decisions requested

| # | Question | Recommendation |
| --- | --- | --- |
| D15 | Are front and back matter sections versioned too? | Yes, through the same table keyed by a polymorphic target, or a twin table; decide in implementation |
| D16 | Autosave coalescing window | 10 minutes of quiet, per scene and account |
| D17 | Pinned revisions | Yes; exempt from retention |
| D18 | Restore through MCP | No; UI and REST only. It is a prose change, so it waits for Phase 3 approvals at the earliest |
| D19 | Lock granularity | Scene, chapter, work; series later if wanted |
| D20 | Does a lock freeze metadata, and do statuses lock automatically? | Metadata stays editable; statuses offer a lock, never apply one |
| D21 | Can MCP comment on a locked scene? | Yes; comments do not change the text, and Apply stays blocked until unlocked |
| D22 | Default retention | 50 per scene per account, per-work override |

### 14.5 Decisions and status (2026-12-22)

The maintainer accepted D15 to D22 as recommended. Revision history and locks are built as their own change on branch `scene-history`, separate from the MCP work. **`docs/scene-history.md` on that branch is now the authoritative requirements document** for R1 to R14; this section stays only as the record of how they arose.

Changes from 14.1 to 14.4 made during implementation, recorded there in full:

- **R3:** autosaves fold only within one open editor (an `edit_session` ID per editor), not per account. Folding per account lost the other tab's text when the author chose "Save mine over it".
- **R6:** restore is refused on locked text even when the chosen revision matches the current text.
- **R7:** the MCP tools `list_scene_revisions` and `get_scene_revision`, and a `locked` flag with its level in MCP read results, were left out of `scene-history` to keep it independent of MCP. They belong to the next MCP change, with `manuscript:read` and chunking like `get_scene`.
- **R13** is enforced by tests: the tool catalog may not contain a lock tool, and `app/mcp_server/` may not refer to lock fields or `set_locked`.

For Phase 2b, `save_content` is the only text-change path and it checks locks inside its own `UPDATE`, so any future MCP write inherits both the revision check and the lock check. Comments anchored with `expected_revision` (14.3) can use `content_revision`, which this change adds.

### 14.6 MCP revision reads and lock flags (2026-12-22)

Built on branch `mcp-history` (`0c79d68`), on top of the history and locks now live in production. Read-only, contract version 1 (additive). **Relay action:** add the four new tools to the allowlist from `docs/mcp-tools-v1.json` on that branch once it is merged.

| Tool | Arguments | Returns |
| --- | --- | --- |
| `list_scene_revisions` | `scene_id`, [`limit`, `before`] | `current_revision`, `total`, `items` (revision, source, reason, restored_from, pinned, word_count, content_hash, created_at, updated_at, is_current), `next_before` |
| `get_scene_revision` | `scene_id`, `revision`, [`offset`, `expected_content_hash`] | the summary fields plus `content` chunked like `get_scene` |
| `list_section_revisions` / `get_section_revision` | `section_id` instead of `scene_id` | the same |

All need `manuscript:read`. Another account's ID and a revision no longer kept (pruned, or folded into a later autosave) both answer `NOT_FOUND`. There is no restore tool (D18).

Every read of manuscript text now also carries `revision`, `locked`, and `lock_level` (`scene`, `chapter`, `work`, or null): `get_scene`, `get_section`, `get_work`, `get_chapter` and its scene summaries, the sections in `get_work`, and the `get_editorial_context` target. The assistant should treat `locked: true` as "do not propose changes to apply" and tell the author that only they can unlock it, in Typecast. Phase 2b comments remain allowed on locked scenes (D21).

## 15. Writing through MCP: requirements (draft, 2026-12-22)

Goal, from the maintainer: ChatGPT writes into Typecast directly (prose and review), instead of the author copying text across. This section turns the earlier write phases (5.4 review writes, 5.5 controlled revisions, 6.2 idempotency) into requirements, now that revision history and locks are live (`docs/scene-history.md`). **Status: draft for review by ChatGPT and decision by the maintainer. Nothing here is built.**

### 15.1 What has changed since sections 4 to 6 were written

- **Every text change is a revision**, attributed and restorable, through one save path (`revisions.save_content`) that checks `expected_revision` and every lock in the same `UPDATE`. An MCP write cannot be lost, cannot overwrite the author's unsaved work silently (the author's open editor gets the conflict banner), and cannot touch locked text.
- **Locks** give the author an explicit way to say "do not touch this", which sections 4.3 and 6.1 tried to infer from work and scene status.
- **The built-in AI assistant already writes prose directly**, setting a checkpoint so the author sees its changes highlighted with Accept and Revert. MCP writes can use the same mechanism.

This makes the app-issued, single-use approval of 4.3 (D7) much less necessary: its purpose was to make a bad write impossible, and the new controls make a bad write visible and reversible instead. See 15.3.

### 15.2 Capability tiers

Each tier is a separate permission: an Entra app role on the relay's token **and** a switch on the integration grant that the author sets in Settings. Effective rights are the intersection, as today. Existing grants stay read-only until the author turns a tier on.

| Tier | Scope | Entra app role | What it allows |
| --- | --- | --- | --- |
| Read (live) | `library:read`, `manuscript:read`, `codex:read`, `comments:read` | `Typecast.Read` | everything in Phase 1 and 14.6 |
| Review (Phase 2b) | `comments:write` | `Typecast.Review` | add comments and suggested replacements; never changes prose |
| Write (Phase 3) | `manuscript:write` | `Typecast.Write` | create scenes and chapters, change the text of unlocked scenes and sections |

Codex writes (5.6) stay out of scope.

### 15.3 Approval model for prose writes (decision D23)

| Option | How it works | Cost |
| --- | --- | --- |
| **A. Apply, then review (recommended)** | The write lands as a new revision with source `mcp` and sets the scene's checkpoint, so the author sees the change highlighted with Accept and Revert (as for the built-in AI). History keeps every earlier version. Locked text is refused | Author reviews after the fact; a wrong change exists until reverted. Mitigated by tiers, locks, rate limits, and one-click revert |
| B. Proposals | The write is stored as a pending proposal; the scene text does not change until the author accepts it in Typecast, which shows the diff | A new table, UI, and an extra step for every change; ChatGPT cannot build on its own previous paragraph until it is accepted |
| C. App-issued approval (4.3) | The author clicks in Typecast to mint a single-use token bound to the scene, revision, and payload hash, and pastes it into ChatGPT | Strongest guarantee; impractical for a writing session |

Recommendation: **A**, with B as a per-grant mode later if A proves too loose. Tool annotations mark prose writes `destructiveHint: true`, so a client that asks for confirmation before destructive actions does so. That is defense in depth, not authorization (4.3).

### 15.4 Review tools (Phase 2b)

As specified in 5.4 and amended by 14.3:

- `add_comments(scene_id, expected_revision, idempotency_key, comments[1..50])`; each comment has `anchor_text`, optional `anchor_from`/`anchor_to` (code points into the exact Markdown), `content` (≤ 8 KiB), optional `suggestion` (≤ 8 KiB).
- The anchor must match exactly and once (or exactly at the given offsets). There is no fuzzy matching. All comments are stored or none.
- `expected_revision` must equal the scene's `content_revision` inside the transaction; otherwise `REVISION_CONFLICT`.
- Each comment records `anchor_revision`, its source (`mcp`), and the grant. The author label comes from the grant (for example "ChatGPT"), never from the arguments.
- Allowed on locked scenes (D21). Apply in the UI stays blocked while locked.
- **Applying an MCP suggestion in the UI is strict.** If the scene has moved past `anchor_revision`, Apply re-finds the anchor exactly and refuses when it is gone or ambiguous. It never uses the fuzzy cascade that legacy comments use.
- MCP cannot resolve, edit, or delete comments in this phase (proposed; see D27).

### 15.5 Write tools (Phase 3)

All need `manuscript:read` and `manuscript:write`, `expected_revision` where text exists, and `idempotency_key`. They go through `save_content` with source `mcp`, and every refusal from it maps to the contract error codes.

| Tool | Arguments | Behaviour |
| --- | --- | --- |
| `write_scene` | `scene_id`, `expected_revision`, `content`, `reason`, `idempotency_key` | Replace the whole text. Up to 100 KiB of Markdown (request cap 256 KiB). Refuses emptying a scene that has text |
| `edit_scene` | `scene_id`, `expected_revision`, `edits[1..20]`, `reason`, `idempotency_key` | Targeted edits in one revision: `replace` (exact unique `old_text`, or exact offsets, plus `new_text`), `insert_after` / `insert_before` (exact unique anchor), `append`. For long scenes, which cannot be resent whole: the 355,890-character test scene is 3.5 times the cap. All edits apply or none; positions refer to the text at `expected_revision` |
| `create_scene` | `chapter_id`, `content`, `title`, `position` (end, or after a scene ID), `idempotency_key` | New scene in an unlocked chapter of an unlocked work |
| `create_chapter` | `work_id`, `title`, `synopsis`, `position`, `idempotency_key` | New chapter in an unlocked work. Front and back matter rules as for the app |
| `write_section` | `section_id`, `expected_revision`, `content`, `reason`, `idempotency_key` | As `write_scene`, for front and back matter |
| `apply_suggestion` | `comment_id`, `expected_revision`, `idempotency_key` | Apply one comment's suggestion with the strict anchor rule of 15.4; resolves it. Needs `comments:read` too |

Not offered: delete, move or reorder, split, restore, metadata or status changes, lock or unlock, Codex writes. The author does those in Typecast.

Every write:

- sets the scene's checkpoint when none is set, so the UI shows the change with Accept and Revert;
- records source `mcp`, the grant, and `reason` on the revision;
- returns a receipt: affected IDs, old and new revision, `content_hash`, word count, editor path, and `replayed`.

### 15.6 Idempotency and audit

- **Receipts table** `mcp_receipts`: keyed by grant and idempotency key (unique), with tool name, canonical payload hash, result JSON (IDs, revisions, hashes; no prose), and a timestamp.
  - The receipt is written in the same transaction as the change.
  - The same key with the same payload returns the stored result, still subject to current authorization.
  - The same key with a different payload returns `IDEMPOTENCY_CONFLICT`.
  - Receipts are kept 30 days, have role `portable.LOCAL` (never exported), and are cleared on restore.
- **Revision attribution:** add `grant_id` (nullable, SET NULL) to `scene_revisions` and `section_revisions`. History then shows "ChatGPT (grant label)" rather than just the account.
- **Comment attribution:** add `source`, `grant_id`, and `anchor_revision` to `comments`.
- **Logs:** every write logs grant, tool, target IDs, revisions, and byte counts, never the prose.

### 15.7 Limits

- **Write budget per grant**, separate from the read budget: 30 writes per hour and 300 per day (proposed, configurable).
- **Size caps:** 100 KiB per `write_scene` or `write_section`, 20 edits and 64 KiB of new text per `edit_scene`, and 50 comments per `add_comments`.
- **Status rule:** to be decided in D25.

### 15.8 What the author sees in Typecast

- MCP changes appear in History with source "ChatGPT" (from the grant label) and its `reason`.
- The changed scene shows the AI-change highlight with Accept and Revert, as for the built-in AI.
- If the author has the scene open with unsaved edits, their next save gets the conflict banner (built in the history change): Compare, Save mine over it, or Discard mine. Nothing is lost either way.
- Settings → AI integrations shows each grant's tiers with switches, last use, and a count of writes in the last 24 hours.

### 15.9 Validation needed from ChatGPT

1. Can a ChatGPT Site relay on Plus call non-read-only tools, and does ChatGPT ask the user before calling a tool marked `destructiveHint: true`? If it never asks, option A relies entirely on the server-side controls, which is acceptable but should be known.
2. The relay must forward `idempotency_key` unchanged on retries and generate a new one per intended change.
3. Can the relay pass a 100 KiB argument? If not, `edit_scene` and `append` carry long text in pieces.

### 15.10 Decisions requested

| # | Question | Recommendation |
| --- | --- | --- |
| D23 | Approval model for prose writes | A: apply, then review, with checkpoint and history (15.3) |
| D24 | Permission tiers | Two new Entra roles (`Typecast.Review`, `Typecast.Write`) plus per-grant switches the author sets |
| D25 | May MCP change text in a scene marked final, or a work marked complete or published, that is not locked? | No: refuse `CONTENT_LOCKED` unless the author locks or unlocks explicitly. Status already means "done" to most authors, and locks stay the one way to say "never" |
| D26 | Structure writes | `create_scene` and `create_chapter` yes; delete, move, and split no |
| D27 | Comment management by MCP | Add only in 2b; resolving its own comments later if needed |
| D28 | Order of delivery | 2b (review), then 3 (write), each to pre-prod first and with its own production enablement step, as for Phases 0 and 1 |
| D29 | Write budget | 30 per hour, 300 per day per grant |

### 15.11 Relay validation results (ChatGPT, 2026-12-24)

Tested live on the pre-prod relay from ChatGPT Plus, with synthetic write tools (no database changes):

| Question (15.9) | Result |
| --- | --- |
| Can a Site relay call non-read-only tools? | **Yes**; both synthetic write tools ran |
| Does ChatGPT ask before a `destructiveHint: true` tool? | **No**; it ran without asking |
| Is the idempotency key kept on retry? | **Yes for retries the relay makes**: the same key returned identical receipts. Retries ChatGPT itself might make are not verified |
| Can a 100 KiB argument pass? | **Yes**; exactly 102,400 bytes arrived through both tools |

Consequences:

- **No client confirmation is relied on.** Every write control is server-side: the permission tiers and the author's per-grant switches (D24), locks, `expected_revision`, the write budget, and history with Accept and Revert. Annotations stay accurate but carry no weight.
- **Idempotency is required, not optional.** The key must be unique per intended change, and the server treats a repeated key with a different payload as `IDEMPOTENCY_CONFLICT`. Because ChatGPT's own retries are unverified, `expected_revision` remains the backstop: a duplicate whole-scene write with a fresh key fails on the stale revision. A duplicate `create_scene` with a fresh key would create a second scene, so `create_*` needs a key and a short-window duplicate check (same chapter, same content hash, within 10 minutes) as well.
- **The 100 KiB cap stands.**
- No ChatGPT-side blocker for Phase 2b. Database mutation, transactional idempotency, and revision protection are validated in Phase 2b itself.

### 15.12 Phase 2b status (2026-12-24)

D24, D27 (for Phase 2b), and D28 accepted. Built on branch `mcp-review` (`a84d89e`); not merged, not deployed.

- **Tool `add_comments`**, contract version 1 (additive). Annotations are `readOnlyHint: false`, `destructiveHint: false`, `idempotentHint: true`. Arguments:
  - `scene_id`;
  - `expected_revision`, from `get_scene`'s `revision`;
  - `idempotency_key`: 8 to 100 of `A-Z a-z 0-9 . _ : -`, new for each batch;
  - `comments[1..50]`, each with `anchor_text` (≤ 2,048 characters), `content` (≤ 8,192 characters), optional `suggestion` (≤ 8,192 characters), and optional `anchor_from`/`anchor_to` (code points, given together). Extra fields are refused, including `author`. Field limits are **characters (Unicode code points)**, as Pydantic counts them, not bytes; the whole request is capped at 256 KiB of bytes by the transport. This supersedes the "8 KiB" and "2 KiB" wording in 5.1 and 15.4 for comments.
- **Result:** `scene_id`, `revision`, `count`, `comments[{id, anchor_from, anchor_to}]`, `editor_path`, `replayed`.
- **Errors:**
  - `FORBIDDEN`: the token lacks `Typecast.Review`, or the author has not switched comments on for the grant;
  - `REVISION_CONFLICT`, with `current_revision`;
  - `ANCHOR_NOT_FOUND` or `ANCHOR_AMBIGUOUS`, with `comment_index` (and `occurrences` for ambiguous);
  - `INVALID_ARGUMENT`;
  - `IDEMPOTENCY_CONFLICT`;
  - `RATE_LIMITED`, with `retry_after_seconds`. The write budget is 30 an hour and 300 a day, on top of the read budget;
  - `NOT_FOUND`.
- **Grant switch:** `PATCH /api/integrations/{grant_id}` with `{comments_write}`, from Settings → AI integrations ("Can add review comments"). A revoked and re-added grant starts read-only.
- **Apply in Typecast** is strict for these comments: the stored span when the scene is unchanged, otherwise an exact unique match, otherwise refused. The comments panel shows the grant's label as the author and flags a comment written on an older revision.
- `list_comments` items gain `source` and `anchor_revision`.
- **Tests:** 18 in `tests/test_mcp_review.py`, run on SQLite and PostgreSQL. Suite: 1,039.

**Rollout, each Azure change approved separately by the maintainer:**

1. Pre-prod Entra: add app role `Typecast.Review` to "Typecast API (pre-prod)" and assign it to the pre-prod relay's service principal.
2. Deploy to pre-prod from `mcp-review`, which runs migration `c5d8e2f71a94`.
3. The maintainer switches comments on for the pre-prod grant.
4. ChatGPT adds `add_comments` to the pre-prod relay, and live acceptance runs on demo data: a batch, an ambiguous anchor, a stale revision, a key replayed and then reused with a different batch, a locked scene, Apply in Typecast, and switching comments off again.
5. Merge, then repeat steps 1 and 3 on production.

### 15.13 Review fixes (ChatGPT review of `a84d89e`; fixed in `380a1b4`)

| Finding | Fix | Test |
| --- | --- | --- |
| **Blocker:** Apply validated the anchor on the text it read but saved without `expected_revision`, so an author edit committing in between could be overwritten | Apply and Revert pass the revision they read to `save_content`. A concurrent edit makes Apply `409 REVISION_CONFLICT`; the resolve and checkpoint roll back with it | PostgreSQL: the author's save holds the row while Apply runs, then commits; Apply is a conflict, prose is the author's, comment unresolved, no checkpoint |
| **Blocker:** grant authorization was checked at token verification, outside the write transaction | Inside the transaction, a no-op conditional `UPDATE` holds the grant row, then checks: not revoked, not expired, still this account's, account active, `comments:write` on. A revoke or switch-off either commits first (the call is `FORBIDDEN`) or waits for the comments to commit | Both engines: revoked, switched off, expired, account deactivated, acting for another account. PostgreSQL: a revoke held uncommitted while the call runs, then committed; nothing stored |
| Replay before ownership | Order inside the transaction: grant, scene ownership, stored result for a retried key, scene revision. A retry after revoke is refused, not replayed; a known key with another account's scene is `NOT_FOUND` | Both engines |
| KiB vs characters | Limits documented as characters (15.12) | Existing oversize test |
| Concurrent duplicate keys | Serialized by the grant hold; the unique constraint remains the backstop | PostgreSQL: four simultaneous calls with one key store one batch and one receipt; three answer `replayed: true` with the same IDs |

The PostgreSQL tests are skipped on the SQLite test database, which is one shared connection, and run in CI's PostgreSQL job. Suite: 1,046 passed, 3 skipped locally.
