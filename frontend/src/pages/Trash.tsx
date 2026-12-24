import { useState } from "react";
import { Link } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { BookOpen, FileText, PenLine, RotateCcw, Trash2, X } from "lucide-react";
import { emptyTrash, listTrash, purgeTrash, restoreTrash, TrashEntry } from "@/api/trash";

const KIND_LABEL: Record<TrashEntry["kind"], string> = {
  work: "Work",
  chapter: "Chapter",
  scene: "Scene",
  section: "Section",
};

function when(iso: string): string {
  const date = new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(iso) ? iso : `${iso}Z`);
  return date.toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
}

function daysLeft(iso: string): number {
  const date = new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(iso) ? iso : `${iso}Z`);
  return Math.max(0, Math.ceil((date.getTime() - Date.now()) / 86_400_000));
}

function describe(item: TrashEntry): string {
  const d = item.detail || {};
  const words = d.words ? `${d.words.toLocaleString()} words` : "";
  const n = (count: number | undefined, one: string) =>
    count == null ? "" : `${count} ${one}${count === 1 ? "" : "s"}`;
  if (item.kind === "work") return [n(d.chapters, "chapter"), words].filter(Boolean).join(" · ");
  if (item.kind === "chapter") return [n(d.scenes, "scene"), words].filter(Boolean).join(" · ");
  if (item.kind === "scene") return [d.chapter_title ? `from ${d.chapter_title}` : "", words].filter(Boolean).join(" · ");
  return (d.section_type || "").replace(/_/g, " ");
}

function Icon({ kind }: { kind: TrashEntry["kind"] }) {
  if (kind === "work") return <BookOpen size={16} className="text-tc-muted" />;
  if (kind === "chapter") return <FileText size={16} className="text-tc-muted" />;
  if (kind === "scene") return <PenLine size={16} className="text-tc-muted" />;
  return <BookOpen size={16} className="text-tc-muted" />;
}

/**
 * Everything the author deleted, until it is purged. Restoring puts back
 * exactly what that delete took, history included.
 */
export default function Trash() {
  const queryClient = useQueryClient();
  const [message, setMessage] = useState<{ text: string; error?: boolean } | null>(null);
  // The app caches queries for a minute; the trash changes from other pages
  // (every delete), so always fetch it fresh when the page opens.
  const { data, isLoading } = useQuery({
    queryKey: ["trash"],
    queryFn: listTrash,
    staleTime: 0,
    refetchOnMount: "always",
  });
  const items = data?.items ?? [];

  const detailOf = (err: unknown, fallback: string) =>
    (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail || fallback;

  const refreshAll = () => {
    queryClient.invalidateQueries({ queryKey: ["trash"] });
    queryClient.invalidateQueries({ queryKey: ["works"] });
    queryClient.invalidateQueries({ queryKey: ["chapters"] });
    queryClient.invalidateQueries({ queryKey: ["scenes"] });
    queryClient.invalidateQueries({ queryKey: ["sections"] });
    queryClient.invalidateQueries({ queryKey: ["work"] });
  };

  const restore = useMutation({
    mutationFn: (item: TrashEntry) => restoreTrash(item.id),
    onSuccess: (_r, item) => {
      setMessage({ text: `Restored "${item.title || KIND_LABEL[item.kind]}".` });
      refreshAll();
    },
    onError: (err) => setMessage({ text: detailOf(err, "Could not restore it."), error: true }),
  });
  const purge = useMutation({
    mutationFn: (item: TrashEntry) => purgeTrash(item.id),
    onSuccess: () => { setMessage(null); refreshAll(); },
    onError: (err) => setMessage({ text: detailOf(err, "Could not delete it."), error: true }),
  });
  const empty = useMutation({
    mutationFn: emptyTrash,
    onSuccess: () => { setMessage({ text: "The trash is empty." }); refreshAll(); },
    onError: (err) => setMessage({ text: detailOf(err, "Could not empty the trash."), error: true }),
  });

  return (
    <div className="p-4 md:p-8 max-w-4xl mx-auto">
      <div className="flex flex-wrap items-center justify-between gap-3 mb-2">
        <h1 className="flex items-center gap-2 text-2xl font-bold">
          <Trash2 size={22} className="text-tc-muted" /> Trash
        </h1>
        {items.length > 0 && (
          <button
            onClick={() => {
              if (confirm(`Delete all ${items.length} item(s) in the trash for good? Their history goes too. This cannot be undone.`)) {
                empty.mutate();
              }
            }}
            disabled={empty.isPending}
            className="px-3 py-2 text-sm rounded-lg border border-tc-error/50 text-tc-error hover:bg-tc-error-subtle disabled:opacity-50"
          >
            Empty trash
          </button>
        )}
      </div>
      <p className="text-sm text-tc-muted mb-6">
        Deleted works, chapters, scenes, and sections stay here for {data?.days ?? 30} days with their
        history, then are deleted for good. Restoring puts back exactly what was deleted.
      </p>

      {message && (
        <div className={`mb-4 flex items-start gap-2 px-3 py-2 rounded-lg text-sm ${message.error ? "bg-tc-error-subtle text-tc-error" : "bg-tc-success-subtle text-tc-success"}`}>
          <span className="flex-1">{message.text}</span>
          <button onClick={() => setMessage(null)} title="Dismiss"><X size={14} /></button>
        </div>
      )}

      {isLoading && <p className="text-sm text-tc-muted">Loading…</p>}
      {!isLoading && items.length === 0 && (
        <div className="text-center py-16 text-tc-muted">
          <Trash2 size={40} className="mx-auto mb-3 opacity-40" />
          <p>The trash is empty.</p>
        </div>
      )}

      {items.length > 0 && (
        <ul className="divide-y divide-tc-subtle border border-tc-subtle rounded-lg bg-tc-overlay/40">
          {items.map((item) => (
            <li key={item.id} className="flex flex-wrap items-center gap-x-4 gap-y-2 px-4 py-3">
              <Icon kind={item.kind} />
              <div className="min-w-0 flex-1">
                <div className="text-sm text-tc-primary truncate">
                  <span className="text-xs uppercase tracking-wide text-tc-muted mr-2">{KIND_LABEL[item.kind]}</span>
                  {item.title || <span className="italic text-tc-muted">Untitled</span>}
                </div>
                <div className="text-xs text-tc-muted">
                  {item.kind !== "work" && (
                    item.inside_trashed_work
                      ? <>in {item.work_title} (also in the trash) · </>
                      : <>in <Link to={`/work/${item.work_id}`} className="hover:text-tc-secondary underline">{item.work_title}</Link> · </>
                  )}
                  {describe(item) && <>{describe(item)} · </>}
                  deleted {when(item.deleted_at)} · {daysLeft(item.purge_after)} days left
                </div>
              </div>
              <button
                onClick={() => restore.mutate(item)}
                disabled={restore.isPending || item.inside_trashed_work}
                title={item.inside_trashed_work ? "Restore its work first" : "Restore"}
                className="flex items-center gap-1 px-3 py-1.5 text-xs rounded-lg bg-tc-accent hover:bg-tc-accent-hover text-tc-primary disabled:opacity-40 disabled:cursor-not-allowed"
              >
                <RotateCcw size={12} /> Restore
              </button>
              <button
                onClick={() => {
                  if (confirm(`Delete "${item.title || KIND_LABEL[item.kind]}" for good? Its history goes too. This cannot be undone.`)) {
                    purge.mutate(item);
                  }
                }}
                disabled={purge.isPending}
                className="px-3 py-1.5 text-xs rounded-lg border border-tc-strong text-tc-muted hover:text-tc-error hover:border-tc-error/50"
              >
                Delete forever
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
