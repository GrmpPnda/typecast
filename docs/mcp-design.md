# Typecast MCP: technical design and implementation contract

**Status:** Proposed for review; no runtime changes in this document.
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
| D3 | AS/provider selection and exact audience/client registration compatibility | VS Code implementation agent + maintainer; Phase 0 |
| D4 | Actual ChatGPT account/Project compatibility and safe Site adapter authentication | Maintainer + integration testing; Phase 0 |
| D5 | SDK release and protocol compatibility matrix, dependency lock | Implementation agent; Phase 0 |
| D6 | Exact migration strategy for old comments/history and archive exclusions/restore epoch | Implementation agent; before writes |
| D7 | Approval UX for external direct prose mutations; defer direct writes if not viable | Maintainer; Phase 3 |
| D8 | Canon distinction beyond existing work/scene status, edition snapshots and Codex revisions | Maintainer; Phase 4 |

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
