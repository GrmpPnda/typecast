import client from "./client";
import { RevisionDetail, RevisionList } from "@/types";

/** Scenes and sections both keep revision history. */
export type RevisionTarget = "scene" | "section";

const base = (kind: RevisionTarget, id: string) =>
  kind === "scene" ? `/scenes/${id}/revisions` : `/sections/${id}/revisions`;

export async function listRevisions(
  kind: RevisionTarget,
  id: string,
  opts: { limit?: number; before?: number } = {}
): Promise<RevisionList> {
  const { data } = await client.get<RevisionList>(base(kind, id), { params: opts });
  return data;
}

export async function getRevision(
  kind: RevisionTarget,
  id: string,
  revision: number
): Promise<RevisionDetail> {
  const { data } = await client.get<RevisionDetail>(`${base(kind, id)}/${revision}`);
  return data;
}

/**
 * Make an earlier revision current. The server saves its text as a new
 * revision, so nothing is lost; it refuses if the text moved on from
 * `expectedRevision` or is locked.
 */
export async function restoreRevision(
  kind: RevisionTarget,
  id: string,
  revision: number,
  expectedRevision: number
): Promise<{ changed: boolean; current_revision: number; restored_from: number }> {
  const { data } = await client.post(`${base(kind, id)}/${revision}/restore`, {
    expected_revision: expectedRevision,
  });
  return data;
}

export async function pinRevision(
  kind: RevisionTarget,
  id: string,
  revision: number,
  pinned: boolean
): Promise<RevisionDetail> {
  const { data } = await client.put<RevisionDetail>(`${base(kind, id)}/${revision}/pin`, {
    pinned,
  });
  return data;
}

/**
 * A random ID for one open editor. Its autosaves fold into one revision on the
 * server; another tab, or a save over a conflict, uses a different one, so the
 * text it replaces is never folded away. randomUUID needs a secure context, so
 * fall back on plain http.
 */
export function newEditSession(): string {
  if (typeof crypto !== "undefined" && "randomUUID" in crypto) return crypto.randomUUID();
  return Array.from({ length: 4 }, () => Math.random().toString(36).slice(2, 10)).join("");
}

/** The server's refusal codes for text changes, read from an axios error. */
export function saveRefusal(
  err: unknown
): { code: "REVISION_CONFLICT"; current: number } | { code: "CONTENT_LOCKED"; level: string } | null {
  const resp = (err as { response?: { status?: number; data?: Record<string, unknown> } })?.response;
  if (resp?.status === 409 && resp.data?.code === "REVISION_CONFLICT") {
    return { code: "REVISION_CONFLICT", current: Number(resp.data.current_revision) };
  }
  if (resp?.status === 423 && resp.data?.code === "CONTENT_LOCKED") {
    return { code: "CONTENT_LOCKED", level: String(resp.data.lock_level) };
  }
  return null;
}
