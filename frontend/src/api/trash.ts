import client from "./client";

export type TrashKind = "work" | "chapter" | "scene" | "section";

/** Something deleted, kept until purge_after (see docs/scene-history.md, part 4). */
export interface TrashEntry {
  id: string;
  kind: TrashKind;
  target_id: string;
  work_id: string;
  work_title: string;
  parent_id: string | null;
  title: string;
  detail: {
    chapter_title?: string | null;
    number?: number | null;
    scenes?: number;
    chapters?: number;
    words?: number;
    author?: string;
    section_type?: string;
  };
  deleted_at: string;
  purge_after: string;
  /** Its work is in the trash too: restore the work instead. */
  inside_trashed_work: boolean;
}

export const listTrash = () =>
  client.get<{ days: number; items: TrashEntry[] }>("/trash").then((r) => r.data);

export const restoreTrash = (id: string) =>
  client.post<{ kind: TrashKind; target_id: string; work_id: string }>(`/trash/${id}/restore`).then((r) => r.data);

/** Delete for good, with its history. */
export const purgeTrash = (id: string) => client.delete(`/trash/${id}`);

export const emptyTrash = () => client.delete("/trash");
