# Sharing: access to works by role, for people and AI integrations

Requirements and design for sharing a work with other accounts and with AI integrations, each at a chosen role. Raised by the maintainer on 2026-12-28. **Status:** decisions S-D1 to S-D8 accepted by the maintainer on 2026-12-28, as recommended. Awaiting ChatGPT's review of the design. Nothing is built.

## 1. Goal

Today every work belongs to exactly one account, and nothing else can reach it: every route answers 404 for someone else's work (`app/api/ownership.py`). An AI integration (an MCP grant) acts for its account across the whole library, with fixed scopes plus one switch for comments.

The maintainer wants:

1. A role per integration for each of the author's works, chosen from a dropdown.
2. The same mechanism for people: one author can let another account read, review, or edit a work.
3. Integrations treated as "just another user" once added: one sharing model, not two.

## 2. Roles

| Role | Can |
| --- | --- |
| **Read** | Read the work: text, notes, Codex entries associated with it, comments, revision history; reading mode; export |
| **Review** | Read, plus add comments and suggestions, and resolve their own comments |
| **Edit** | Review, plus change text, create and reorder scenes, chapters, and sections, apply suggestions, edit associated Codex entries, move items to the trash, and restore their own deletions |
| **Admin** | Edit, plus lock and unlock, restore anything from the work's trash, change work settings and retention, and share the work with others up to Edit |
| **Owner** | Admin, plus delete forever, empty the work's trash, transfer ownership, and grant or remove Admin. Exactly one per work, and it is never granted by a share |

Each role includes everything below it. Install administrators get no exception: managing accounts does not give access to anyone's manuscripts, as today.

## 3. Requirements

**S1. Shares.** A share gives one principal one role on one work, or on one series and therefore on every work in it, including works added later (S-D1). Table `shares`: `work_id` or `series_id`, `principal_type` (`user` or `integration`), `principal_id`, `role`, `granted_by`, `created_at`. A principal's role on a work is the highest of its work share and its series share.

**S2. Integrations are principals.** An integration grant (today's `integration_grants` row) is a principal like an account. The AI integrations panel gets a role dropdown per work, and a default role for works without one (S-D4). The grant's Entra app role is a **ceiling**:

| Entra role | Highest effective role |
| --- | --- |
| `Typecast.Read` | Read |
| `Typecast.Review` | Review |
| `Typecast.Write` (Phase 3) | Edit |

An integration can never be Admin or Owner, and can never lock, unlock, restore, purge, or share (R13 still holds). Effective role = lower of (share role, Entra ceiling). The current comments switch becomes "Review" in the dropdown, migrated as such.

**S3. People.** The owner (or an Admin, up to Edit) shares by entering the email of an existing account on this install. Sending invitations to people without accounts is out of scope: an install administrator creates the account first, as today (S-D3). The shared work appears in the recipient's Library under "Shared with me", marked with the owner's name and their role.

**S4. One authorization check.** `ownership.py` changes from "owned or 404" to "the caller's role on the resource's work is at least the route's required role, or 404".

- Every route declares the role it needs: Read for reads, Review for comment creation, Edit for text and structure changes, Admin for locks, settings, and sharing, Owner for purge and transfer.
- Below the required role answers **404 when the caller has no role**, so existing IDs stay unprobeable, and **403 when the caller has some role but not enough**.
- The route-table tests in `tests/test_authorization.py` generalize: every route has a declared role, and every role boundary is probed.

**S5. Codex.** A Codex entry is visible to a principal if it is associated with a work or series they can read. Editing it needs Edit on every work and series it is associated with, so a shared entry cannot be changed through a narrower share. Unassociated ("global") entries stay owner-only.

**S6. Lists filter by role.** Lists, search, and counts are filtered by access before paging, so a principal never learns how many works exist that they cannot see. The MCP library tools filter the same way, replacing today's "this account's library".

**S7. Attribution.** Revisions, comments, trash entries, and locks record which principal acted, as they record the account today. History shows "Edited by Alex" or "ChatGPT".

**S8. Existing protections apply to everyone.** Locks, `expected_revision` conflicts, the trash, and retention work as now for every principal. Two people editing the same scene get the conflict banner, not a silent overwrite.

**S9. Removing access.** Revoking a share takes effect on the next request: the write transaction re-checks the role, as Phase 2b does for grants. A principal's comments and revisions stay, attributed.

**S10. Backups and import.** Shares are bound to accounts on one install. Like grants, they are never exported (`portable.LOCAL`). An import gives the importer ownership of everything, as today.

## 4. What changes for the existing MCP integration

- The grant's whole-library read access becomes the **default role "Read"**, so nothing changes for the author on migration.
- The comments switch becomes role "Review", as the default or per work.
- Phase 3 write tools (design doc section 15) then need effective role **Edit** on the target work, in place of a separate `manuscript:write` scope. The Entra `Typecast.Write` role caps it.

## 5. Delivery

| Step | Contents | Visible change |
| --- | --- | --- |
| A | `shares` table, role resolution, and the single role check (S4), with owner as the only role anyone holds; every route declares its role; tests prove no behaviour changed | None |
| B | Integrations as principals: per-work role dropdown and default role in AI integrations; MCP library tools filter by role (S2, S6) | The dropdown the maintainer asked for |
| C | Sharing with people at Read and Review: share dialog on the work page, "Shared with me" in the Library | Others can read and comment |
| D | Edit and Admin for people (S2 table): attribution in history, a trash that is per work for Admins | Co-editing |
| E | MCP Phase 3 write tools on the Edit role | ChatGPT can write prose |

Step A is the risky one: it rewrites the authorization of every route. It ships on its own, with no visible change, and its tests must show identical behaviour for single-owner installs before anything else builds on it.

## 6. Decisions (all accepted 2026-12-28)

| # | Question | Decision |
| --- | --- | --- |
| S-D1 | Share at which levels? | Work and series (series covers its works, including future ones). Not chapter or scene: too fine to manage, and locks already protect parts of a work |
| S-D2 | Role ladder | Read, Review, Edit, Admin, plus an implicit single Owner, as in section 2 |
| S-D3 | Share with whom? | Existing accounts on this install, by email. No invitations by email |
| S-D4 | Integration defaults | A default role for all of the author's works (migrated as Read) plus per-work overrides, including "No access" |
| S-D5 | Entra roles for integrations | A ceiling (S2), not the grant itself |
| S-D6 | Can an Admin share? | Yes, up to Edit; only the owner grants Admin |
| S-D7 | Who sees the trash of a shared work? | Admins and the owner; Editors see and restore only their own deletions; purge is owner-only |
| S-D8 | Order | Step B (the integration dropdown) before people (C, D), since that is the immediate need; step A first regardless |
