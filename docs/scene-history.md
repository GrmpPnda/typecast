# Scene revision history, locking, and trash

Requirements, decisions, and implementation contract for revision history and locking of manuscript text (parts 1 to 3, sections 1 to 7), and for the trash (section 8). Raised by the maintainer on 2026-12-22, before any MCP write capability, and built as a separate change from the MCP work (branch `scene-history`). The MCP design (`docs/mcp-design.md`, section 14) depends on this document and does not repeat it.

**Status:** live in production since 2026-12-22 (`7e60b3c`, schema migration `a7c2e9d14b60`). The MCP read side (R7, R13) follows on branch `mcp-history`.

## 1. Purpose

Two protections for the author's text, useful whether or not any external client ever writes to Typecast:

1. **History.** Every change to a scene's or front/back matter section's Markdown is kept as a revision. The author can list revisions, read any one in full, compare any two, and restore an old one without losing anything.
2. **Locks.** The author can lock a scene, a chapter, or a whole work. Nothing can change locked text until the author unlocks it in the Typecast app. MCP can never change locked text and can never unlock.

## 2. Decisions

All accepted by the maintainer on 2026-12-22.

| # | Question | Decision |
| --- | --- | --- |
| D15 | Are front and back matter sections versioned too? | Yes. Twin table `section_revisions`, same rules as scenes |
| D16 | Autosave coalescing window | 10 minutes of quiet, per open editor (see R3 for the refinement made during implementation) |
| D17 | Pinned revisions | Yes. Exempt from retention and never pruned |
| D18 | Restore through MCP | No. UI and REST only |
| D19 | Lock granularity | Scene, chapter, and work. Series later if wanted |
| D20 | Does a lock freeze metadata, and do statuses lock automatically? | Metadata stays editable. Marking a work complete or published offers a lock and never applies one |
| D21 | Can MCP comment on a locked scene? | Yes. Comments do not change the text; Apply stays blocked until unlocked |
| D22 | Default retention | 50 revisions per scene or section, per account, with a per-work override |

## 3. Requirements

### 3.1 Revision history

**R1. Every content change is a revision.** Each committed change to a scene's or section's Markdown stores a full snapshot with: target ID, `revision` (an integer that only goes up, unique per target), `content`, `word_count`, `content_hash` (`sha256:` of the UTF-8 text), `source`, `actor_user_id`, `reason`, `restored_from`, `pinned`, `edit_session`, and timestamps. The target's `content_revision` holds the current number. A save that does not change the text creates no revision and does not advance the number. Metadata changes (title, status, notes) never create revisions.

Sources: `baseline` (history began), `created`, `editor`, `ai_chat`, `comment_apply`, `comment_revert`, `comment_rewrite`, `restore`, `split`, `import`. Stored as a string, so a new source needs no enum migration.

**R2. One choke point, enforced.** `app/services/revisions.save_content` is the only way to change existing text. In one transaction it:

- runs one conditional `UPDATE ... RETURNING` that checks the expected revision and every lock (the scene's, its chapter's, its work's) in its `WHERE` clause, so neither check can race the write;
- increments `content_revision` in the same statement, so two writers cannot both get the same number even when neither passes an expected revision;
- writes the snapshot, then prunes to the retention limit (R5).

It refuses with `ContentLockedError` (HTTP 423, `CONTENT_LOCKED`, `lock_level`) or `RevisionConflictError` (HTTP 409, `REVISION_CONFLICT`, `current_revision`) and changes nothing. It does not commit; the caller does.

Two session listeners in `app/models/_revision_events.py` make bypassing it impossible:

- assigning `content` on a scene or section that already exists in the database raises `DirectContentWriteError`, in tests and in production, so a forgotten code path fails loudly instead of writing unversioned, unlocked text;
- a scene or section inserted without history gets revision 1 in the same flush, whoever created it. Creators tag the source with `obj._revision_source` or a `creating("import")` block; the default is `created`.

Writers routed through it (inventory of 2026-12-22): REST scene create and update, split (both halves), section create and update, comment apply, comment revert, rewrite from comments, AI `create_chapter` and `write_scene`, markdown import, and portable import and restore.

`expected_revision` is optional on `PUT /api/scenes/{id}` and `PUT /api/sections/{id}` so that a tab still running the previous frontend keeps working during a deployment; the server logs a warning when it is missing. The current frontend always sends it. Make it required once old tabs have aged out.

**R3. Autosave is coalesced, per editor.** Consecutive `editor` saves fold into the latest revision, updating it in place and giving it the new number, when all of these hold:

- the save carries an `edit_session` (a random ID the frontend creates per open editor) equal to the latest revision's;
- the same account made the latest revision;
- less than `COALESCE_WINDOW` (10 minutes) has passed since that revision was last updated;
- the latest revision is not pinned and no revision was restored from it.

Every other save creates a new revision. *Refinement made during implementation:* the first version folded any two editor saves by the same account. Testing found that "Save mine over it" after a conflict then folded the other tab's text away, losing it from history. Keying on the editor session fixes that: another tab, another device, an API client without a session, and an explicit overwrite each start a new revision. Folding gives a revision a new number, so history numbers can have gaps (1, 3, 6); numbers are never reused.

**R4. Baseline.** Migration `a7c2e9d14b60` writes revision 1 (`baseline`) holding every existing scene's and section's current text. `ensure_baselines()` does the same after a restore or import of an archive made before history existed. Every text therefore has a revision to compare against.

**R5. Retention.** `users.revision_retention` sets the account default (null means 50); `works.revision_retention` overrides it for one work (null inherits). Values: 1 to 1,000, or 0 for unlimited. After each new revision, the oldest unpinned revisions beyond the limit are deleted in the same transaction. Pinned revisions do not count toward the limit. The current revision is the newest, so it is never pruned. Lowering the limit prunes lazily, one scene at a time on its next save, so a settings change can never bulk-delete history; both settings screens say so.

**R6. Restore never deletes history.** Restoring revision N saves N's text through `save_content` as a new revision (`source = restore`, `restored_from = N`). Nothing is removed or renumbered, so the text being replaced stays in the history. Restore requires `expected_revision` and is refused on locked text even when the chosen revision matches the current text, so the button behaves the same for every revision.

**R7. Retrieval.**

| Surface | List | Get one | Restore | Pin | Diff |
| --- | --- | --- | --- | --- | --- |
| REST, scenes | `GET /api/scenes/{id}/revisions?limit=&before=` | `GET /api/scenes/{id}/revisions/{n}` | `POST /api/scenes/{id}/revisions/{n}/restore` `{expected_revision}` | `PUT /api/scenes/{id}/revisions/{n}/pin` `{pinned}` | client side |
| REST, sections | `/api/sections/{id}/revisions...` | same | same | same | client side |
| UI | History panel from the scene menu, the full-screen editor, and the section page | full text view | Restore button with confirmation | Pin / Unpin | inline or side by side, against the previous revision, the current text, or any revision |
| MCP | `list_scene_revisions`, `list_section_revisions` (`manuscript:read`) | `get_scene_revision`, `get_section_revision`, chunked like `get_scene` | **never** (D18) | no | not needed |

The list returns `current_revision`, `retention`, `total`, newest-first `items`, and `next_before` for paging. Revision numbers are scoped by the scene or section ID beside them in the path, which `enforce_path_ownership` checks; `revision` is listed in `ownership.NOT_OWNED_PARAMS` for that reason.

The MCP tools (branch `mcp-history`) read through `app/services/library.py` with the same owner filter as every other MCP read, so another account's scene or section answers `NOT_FOUND`. They omit `actor_user_id`, since every revision belongs to the granting account. A revision that is no longer kept (pruned, or folded into a later autosave) answers `NOT_FOUND`. Reading past the first chunk needs `expected_content_hash`, as for `get_scene`. The tool list is in `docs/mcp-tools-v1.json` (contract version 1, now 17 tools; the additions are backward compatible).

Every MCP read of manuscript text also reports `revision` (the current `content_revision`), `locked`, and `lock_level`: `get_scene`, `get_section`, `get_work`, `get_chapter` (for the chapter and each scene summary), the sections listed by `get_work`, and the target of `get_editorial_context`. The server's instructions tell the client that locked text can be unlocked only by the author, in Typecast.

**R8. Diff.** `frontend/src/diff.ts` implements Myers' O(ND) algorithm in its linear-space form (middle snake, split, recurse) after trimming the common prefix and suffix. Tokens are words, single punctuation marks, and whitespace runs, so the text rebuilds exactly and a changed comma shows as one mark rather than a changed word. The previous LCS table needed (old words x new words) cells, 3.6 billion for a 60,000-word scene against its last revision. A deadline (2 seconds by default) bounds unrelated texts: past it, the remaining span is reported as one deletion and one insertion, which is coarse but correct. `diffRanges` (the AI-edit highlighting) uses the same algorithm.

**R9. Backup and import.** `scene_revisions` and `section_revisions` are manuscript data (`portable.CONTENT`): included in backup archives and merge imports with their numbers kept, and their `actor_user_id` rewritten to the importer like every other account reference. Archives without them get baselines on load.

### 3.2 Locks

**R10. Three levels.** `locked_at` and `locked_by` on scenes, chapters, and works. A scene is effectively locked if it, its chapter, or its work is locked; responses carry `lock_level` (`scene`, `chapter`, `work`, or null) for scenes and chapters, and for sections, which lock with their work. Only the owner can lock or unlock, through `POST`/`DELETE /api/{scenes,chapters,works}/{id}/lock`, which the UI calls. Clearing a lock clears only that level's own lock: a scene inside a locked chapter stays locked.

**R11. What a lock blocks.**

| Locked | Refused | Still allowed |
| --- | --- | --- |
| Scene (or its chapter or work) | text changes from any source, restore, split, delete, moving (`sort_order`), comment Apply, Revert, and Rewrite | title, status, point of view, notes; adding, reading, and resolving comments; pinning revisions; reading history |
| Chapter | everything above for its scenes, plus adding scenes, deleting the chapter, moving or renumbering it | title, synopsis, notes |
| Work | everything above for all its chapters and scenes, plus adding, deleting, and reordering chapters; adding, editing the text of, deleting, and reordering sections; deleting the work | work metadata, section titles and options |

Deleting a chapter is also refused if any scene in it is locked, and deleting a work if anything in it is locked.

**R12. Enforced by the server.** The UI hides editing controls on locked text, but the guard is in `save_content`'s statement and in each structural endpoint's transaction, so a stale tab, the built-in AI assistant, or any other client is refused the same way. The AI tools return a plain error ("The author must unlock it in Typecast first") instead of raising.

**R13. MCP never changes locked text and never unlocks.** No MCP tool sets or clears a lock, and no scope or grant can allow it. `tests/test_locks.py` fails if the MCP tool catalog gains a tool with "lock" in its name or if any module in `app/mcp_server/` refers to `set_locked`, `locked_at`, or `locked_by`. Future MCP writes go through `save_content`, so they inherit the lock check. Phase 3 approvals cannot override a lock.

**R14. Locks are separate from status.** Saving a work as complete or published in Work settings asks whether to lock it; marking a scene final changes nothing. No status locks anything by itself.

## 4. Data model

Migration `a7c2e9d14b60` (revises `f3a91c7d2e58`). Columns only on existing tables and no batch mode, because batch mode on SQLite rebuilds a referenced table by copy-and-drop and cascade-deletes its children. Inline foreign keys on SQLite are written out by hand because Alembic drops them from `ADD COLUMN` silently.

| Table | New columns |
| --- | --- |
| `scenes` | `content_revision` (not null, default 1), `locked_at`, `locked_by` → users (SET NULL) |
| `sections` | `content_revision` |
| `chapters` | `locked_at`, `locked_by` |
| `works` | `locked_at`, `locked_by`, `revision_retention` |
| `users` | `revision_retention` |
| `scene_revisions`, `section_revisions` (new) | target ID → scene/section (CASCADE), `actor_user_id` → users (SET NULL), `revision`, `content`, `word_count`, `content_hash`, `source`, `reason`, `restored_from`, `pinned`, `edit_session`; unique (target, revision); indexed by target |

Deleting a scene or section deletes its history (database cascade). Revisions store full text; storage grows with the retention limit times the scene size. The largest test scene, 355,890 characters, kept at the default 50, is about 18 MB.

Verified on a copy of the development database (121 scenes): upgrade gave every scene a matching baseline, comments and chapters were untouched, integrity and foreign-key checks passed, and downgrade then upgrade ran cleanly.

## 5. Frontend behaviour

- **Inline scene editor** (chapter view): records the revision it opened on and sends it with Save. A refused save keeps the text in the editor and shows "changed somewhere else" with Compare, Save mine over it (a new revision; the other version stays in history), and Discard mine.
- **Full-screen editor:** autosaves 1.5 seconds after typing stops, one save at a time; a save that arrives during another is sent afterwards with the revision the first produced. On a conflict, autosave stops until the author chooses. A refetch, such as when the window regains focus, never replaces unsaved text. A locked scene opens read-only. *Found while building this:* autosave had never fired on that page, because the keyboard-shortcut effect's cleanup ran on every keystroke and cancelled the timer; only Save and Cmd+S saved. Fixed.
- **Sections:** the same Save, conflict, and history behaviour as the inline editor.
- **Locks:** lock badges on scenes, chapters, works, and sections; lock and unlock from the scene menu, the chapter header, and the work page; editing, split, delete, insert, reorder, and add controls are hidden when locked; Apply, Rewrite, and Revert are disabled with "Unlock the ... to ...". Refusals that still reach the server (a lock set in another tab) are shown with the server's message.
- **Settings:** Revision history (account default) in Settings; per-work override in Work settings, which also offers a lock when the status becomes complete or published.

## 6. Tests

| Suite | Covers |
| --- | --- |
| `backend/tests/test_revisions.py` (32) | revision 1 on create; exact text round trip (CRLF, emoji, quotes); no revision for unchanged text or metadata; stale saves refused; two sessions racing for one revision; atomic increments without an expected revision; direct assignment raising; folding within one editor; two editors never folding; no session never folding; other sources never folding; pins and restores not folded into; retention with pins; lazy pruning; work override and unlimited; null default; out-of-range values; restore as a new revision; stale restore refused; paging; split, comment apply and revert, AI writes, markdown import, and deletion; baselines; sections |
| `backend/tests/test_locks.py` (14) | every scene text path refused while locked, with nothing changed; metadata and comments still allowed; unlock; lock checked inside the write statement after the writer loaded the scene; chapter and work locks reaching everything inside; deletion protected by locks inside; moving a locked chapter; statuses never locking; the AI assistant refused; MCP never touching locks |
| `backend/tests/test_archive.py` (+2) | history exported and imported with numbers and ownership; baselines for archives without history |
| `backend/tests/test_authorization.py` | the new routes, through the existing route-table probes: another account gets 404, the owner gets through |
| `backend/tests/test_mcp_library.py` (+10 on `mcp-history`) | the four revision tools: listing, exact text, paging, `NOT_FOUND` for a revision not kept, chunking with the hash, sections, another account's IDs; `locked` and `lock_level` on every read at scene, chapter, and work level. Removing the owner filter from the section lookup fails 2 tests |
| `frontend/scripts/check-diff.mjs` (`npm run test:diff`) | the diff rebuilds both texts and is minimal on 3,000 random pairs against an exact LCS; 60,000 words with 3 edits in under a second; unrelated texts stop at the deadline |

CI runs `test_revisions.py` and `test_locks.py` against PostgreSQL 16 as well as SQLite, because the save path depends on `UPDATE ... RETURNING` with correlated lock subqueries, and the diff check in the frontend job. Full backend suite: 1,007 tests.

Checked in a browser against a scratch install: lock badges, the history panel (inline and side by side), restore, the conflict banner and "Save mine over it" keeping the other version, autosave folding in the full-screen editor, the read-only locked view, both retention settings, and the work lock.

## 7. Known limitations and follow-ups

1. **Restore of a whole install can repeat revision numbers.** After an administrator restores a backup, a tab left open from before could hold an `expected_revision` that matches again (the ABA case). A full restore is a maintenance operation; reload open tabs after it. A content epoch would close this if ever needed.
2. **Legacy comment Apply still matches anchors loosely.** It now goes through `save_content`, so it is versioned and lock-checked, but it still uses `_find_anchor`'s fuzzy cascade. Strict anchors for externally created comments are MCP Phase 2b.
3. **`expected_revision` is optional** on the REST update endpoints (R2). Make it required after a release.
4. **No frontend component tests.** The diff has a script; the editors were verified in the browser only.
5. **MCP writes** (Phase 2b review comments, Phase 3 prose changes) are not built. They must go through `save_content`, which gives them the revision and lock checks.

## 8. Trash (requirements, 2026-12-24)

Asked by the maintainer on 2026-12-24: "Do we have a recovery for deleted scenes?" Until now, no: deleting a scene erased it and its history together (database cascade), and the only fallbacks were a whole-install backup restore or Azure's point-in-time restore of the entire database. Built on branch `trash`; not merged, not deployed. Migration `d9f4b6a2c813`.

### 8.1 Requirements

**T1. Deleting moves to the trash.** Deleting a work, chapter, scene, or front/back matter section no longer erases it. The row, and every live row inside it (a chapter's scenes; a work's chapters, scenes, and sections), is stamped with `deleted_at`, `deleted_by`, and the `trash_id` of one `trash_items` row. Revisions and comments are untouched. The REST endpoints are unchanged (`DELETE` still answers 204).

**T2. Trashed items disappear everywhere.** A session-level filter (`app/models/_trash_events.py`) adds `deleted_at IS NULL` to every ORM `SELECT` for the four tables, including joins, aliases, and relationship loads. Trashed items are therefore absent from:

- lists, reading mode, and export;
- word counts and search;
- the AI assistant's context and every MCP read;
- the ownership check, so a trashed ID answers 404 like an unknown one.

Code that must see the trash opts out per statement (`include_deleted=True`); only `app/services/trash.py` does.

**T3. Locks still apply.** Nothing locked, or inside something locked, can be deleted (R11). Restoring into a locked chapter or work is refused (423).

**T4. Restore puts back exactly what the delete took.** Restoring clears the stamps for that one trash item. Anything trashed separately before it stays in the trash: delete a scene, then its chapter, and restoring the chapter brings back its other scenes, while the first scene stays in the trash.

- A scene goes back to its old position, and a chapter to its old place in the work, moving later ones down if the position was taken in the meantime.
- A restore needs its parent restored first (a scene's chapter and work; a chapter's or section's work), and says so (409).
- A restored scene keeps its whole history.

**T5. Purge.** Items are deleted for good, with their revisions, comments, and (for works) images and Codex links, when:

- they are past `purge_after`: `TYPECAST_TRASH_DAYS`, default 30, after deletion. Purging runs at startup and whenever the trash is listed;
- the author chooses "Delete forever" on an item;
- the author chooses "Empty trash".

Purging a work also removes the trash entries for things inside it.

**T6. The trash is per account.** `GET /api/trash` lists the account's items, newest first, with kind, title, work, counts, deletion date, and purge date. Items inside a work that is itself in the trash are marked; their Restore waits for the work. `POST /api/trash/{id}/restore`, `DELETE /api/trash/{id}` (delete forever), and `DELETE /api/trash` (empty). `trash_id` is an owned path parameter (`ownership.py`, kind `trash_item`), so another account's item answers 404.

**T7. Backups keep the trash.** Backups read every row through plain connections, so trashed rows and `trash_items` (`portable.CONTENT`) travel with an archive and restore still trashed.

**T8. MCP and the built-in AI cannot see or restore the trash.** There is no MCP tool for it, and T2 hides trashed text from every MCP read.

### 8.2 Behaviour in the app

- **Trash page** at `/trash`, in the sidebar. Each item shows Restore and Delete forever; the page has Empty trash. Both permanent actions ask first and say that history goes too.
- **Confirmations:** delete confirmations now say "Move … to the Trash? You can restore it from the Trash."
- **Untitled scenes** are listed by their first words, so you can tell them apart.

### 8.3 Tests

| Suite | Covers |
| --- | --- |
| `tests/test_trash.py` (17) | a deleted scene leaves its chapter, reads, updates, history, and exports; chapters take their scenes; works leave the library; locked items cannot be deleted; restore returns a scene to its place with its history; a taken position moves later scenes down; a chapter restore brings back only what it took; a scene waits for its chapter; items in a trashed work are marked and wait for the work; restore into a locked chapter is refused; sections; Delete forever takes history and comments; expiry purge on listing and for all accounts; Empty trash; backups include trashed rows |
| `tests/test_mcp_library.py` (+1) | trashed scenes absent from MCP reads, history, chapters, and search |
| `tests/test_authorization.py` | the trash routes, through the route-table probes |

CI runs `test_trash.py` on PostgreSQL too. Checked in a browser on a scratch install: the Trash page listing a section, a chapter, and a scene, and restoring the scene to its original first position.

### 8.4 Limits and follow-ups

1. **Uploaded image files** of a purged work stay on disk, as they did when works were deleted outright before. A sweep for unreferenced uploads would reclaim them.
2. **No undo toast:** after a delete, the item is recovered from the Trash page, not from a notice where it was deleted.
3. **Migration order with Phase 2b:** `d9f4b6a2c813` and Phase 2b's `c5d8e2f71a94` both follow `a7c2e9d14b60`. Whichever branch merges second must change its `down_revision` to the other's, or startup fails on two heads.

