import { useEffect, useMemo, useState } from "react";
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Columns2, History, Lock, Pin, PinOff, RotateCcw, Rows3, X } from "lucide-react";
import {
  getRevision,
  listRevisions,
  pinRevision,
  restoreRevision,
  RevisionTarget,
  saveRefusal,
} from "@/api/revisions";
import { DiffSegment, diffStats, diffText } from "@/diff";
import { RevisionSummary } from "@/types";

const SOURCE_LABELS: Record<string, string> = {
  baseline: "History began",
  created: "Created",
  editor: "Edited",
  ai_chat: "AI assistant",
  comment_apply: "Suggestion applied",
  comment_revert: "Reverted AI changes",
  comment_rewrite: "AI rewrite from comments",
  restore: "Restored",
  split: "Split",
  import: "Imported",
};

function sourceLabel(r: RevisionSummary): string {
  if (r.source === "restore" && r.restored_from) return `Restored revision ${r.restored_from}`;
  return SOURCE_LABELS[r.source] || r.source;
}

function when(iso: string): string {
  // The server sends UTC; SQLite drops the zone, so add it back if missing.
  const date = new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(iso) ? iso : `${iso}Z`);
  return date.toLocaleString(undefined, {
    day: "numeric", month: "short", year: "numeric", hour: "numeric", minute: "2-digit",
  });
}

type Compare = "previous" | "current" | number;

interface Props {
  kind: RevisionTarget;
  id: string;
  title: string;
  /** Why the text cannot be restored, when it is locked. */
  lockLevel?: string | null;
  onClose: () => void;
  /** Called after a restore with the new current revision. */
  onRestored?: (currentRevision: number) => void;
}

/**
 * Revision history for one scene or section: browse every saved version, see
 * its text or what changed, pin it, or restore it. Restoring saves the old
 * text as a new revision, so nothing in the history is lost.
 */
export default function RevisionHistory({ kind, id, title, lockLevel, onClose, onRestored }: Props) {
  const queryClient = useQueryClient();
  const [selected, setSelected] = useState<number | null>(null);
  const [view, setView] = useState<"changes" | "text">("changes");
  const [layout, setLayout] = useState<"inline" | "side">("inline");
  const [compare, setCompare] = useState<Compare>("previous");
  const [error, setError] = useState<string | null>(null);

  const list = useInfiniteQuery({
    queryKey: ["revisions", kind, id],
    queryFn: ({ pageParam }) =>
      listRevisions(kind, id, { limit: 50, ...(pageParam ? { before: pageParam } : {}) }),
    initialPageParam: 0,
    getNextPageParam: (last) => last.next_before ?? undefined,
  });
  const items = useMemo(() => list.data?.pages.flatMap((p) => p.items) ?? [], [list.data]);
  const head = list.data?.pages[0];

  useEffect(() => {
    if (selected === null && items.length) setSelected(items[0].revision);
  }, [items, selected]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const index = items.findIndex((r) => r.revision === selected);
  const previous = index >= 0 ? items[index + 1] : undefined;
  const compareRevision: number | null =
    compare === "previous"
      ? previous?.revision ?? null
      : compare === "current"
        ? head?.current_revision ?? null
        : compare;

  const detail = useQuery({
    queryKey: ["revision", kind, id, selected],
    queryFn: () => getRevision(kind, id, selected!),
    enabled: selected !== null,
  });
  const other = useQuery({
    queryKey: ["revision", kind, id, compareRevision],
    queryFn: () => getRevision(kind, id, compareRevision!),
    enabled: compareRevision !== null && compareRevision !== selected,
  });

  // The older text is always on the left, whichever was picked first.
  const segments: DiffSegment[] | null = useMemo(() => {
    if (!detail.data) return null;
    if (compareRevision === null || compareRevision === selected) return null;
    if (!other.data) return null;
    const [older, newer] =
      other.data.revision < detail.data.revision ? [other.data, detail.data] : [detail.data, other.data];
    return diffText(older.content, newer.content);
  }, [detail.data, other.data, compareRevision, selected]);
  const stats = segments ? diffStats(segments) : null;

  const restore = useMutation({
    mutationFn: () => restoreRevision(kind, id, selected!, head!.current_revision),
    onSuccess: (result) => {
      setError(null);
      queryClient.invalidateQueries({ queryKey: ["revisions", kind, id] });
      queryClient.invalidateQueries({ queryKey: kind === "scene" ? ["scenes"] : ["sections"] });
      queryClient.invalidateQueries({ queryKey: [kind, id] });
      setSelected(result.current_revision);
      onRestored?.(result.current_revision);
    },
    onError: (err) => {
      const refusal = saveRefusal(err);
      if (refusal?.code === "REVISION_CONFLICT") {
        setError("The text changed while you were looking. The list has been refreshed; try again.");
        queryClient.invalidateQueries({ queryKey: ["revisions", kind, id] });
      } else if (refusal?.code === "CONTENT_LOCKED") {
        setError(`This ${refusal.level} is locked. Unlock it to restore a revision.`);
      } else {
        setError("Restore failed. Nothing was changed.");
      }
    },
  });

  const pin = useMutation({
    mutationFn: (r: RevisionSummary) => pinRevision(kind, id, r.revision, !r.pinned),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["revisions", kind, id] }),
  });

  const selectedSummary = index >= 0 ? items[index] : undefined;
  const isCurrent = selectedSummary?.is_current ?? false;

  const handleRestore = () => {
    if (!selectedSummary || !head) return;
    const message =
      `Restore revision ${selectedSummary.revision}?\n\n` +
      `Its text becomes the current text as a new revision. ` +
      `The current text (revision ${head.current_revision}) stays in the history.`;
    if (confirm(message)) restore.mutate();
  };

  return (
    <div className="fixed inset-0 z-50 flex items-stretch md:items-center justify-center bg-tc-page/70 md:p-6">
      <div className="flex flex-col w-full md:max-w-6xl h-full md:h-[85vh] bg-tc-base md:rounded-xl border border-tc-subtle shadow-2xl overflow-hidden">
        <div className="flex items-center gap-2 px-4 py-3 border-b border-tc-subtle">
          <History size={16} className="text-tc-accent" />
          <h2 className="text-sm font-medium text-tc-primary truncate">History: {title}</h2>
          {head && (
            <span className="text-xs text-tc-muted hidden sm:inline">
              {head.total} revision{head.total === 1 ? "" : "s"} ·{" "}
              {head.retention === 0 ? "keeping all" : `keeping ${head.retention}`} (pinned ones always)
            </span>
          )}
          {lockLevel && (
            <span className="flex items-center gap-1 text-xs text-tc-warning">
              <Lock size={12} /> {lockLevel} locked
            </span>
          )}
          <button onClick={onClose} className="ml-auto p-1.5 text-tc-muted hover:text-tc-secondary rounded" title="Close">
            <X size={16} />
          </button>
        </div>

        <div className="flex flex-col md:flex-row flex-1 min-h-0">
          <ol className="md:w-72 shrink-0 max-h-48 md:max-h-none overflow-y-auto border-b md:border-b-0 md:border-r border-tc-subtle">
            {items.map((r) => (
              <li key={r.revision}>
                <button
                  onClick={() => setSelected(r.revision)}
                  className={`w-full text-left px-4 py-2.5 border-b border-tc-subtle/50 transition-colors ${
                    r.revision === selected ? "bg-tc-accent/10" : "hover:bg-tc-hover"
                  }`}
                >
                  <div className="flex items-center gap-2">
                    <span className="text-sm font-medium text-tc-primary">#{r.revision}</span>
                    {r.is_current && (
                      <span className="text-[10px] uppercase tracking-wide px-1.5 py-0.5 rounded bg-tc-accent/20 text-tc-accent">
                        current
                      </span>
                    )}
                    {r.pinned && <Pin size={12} className="text-tc-warning" />}
                    <span className="ml-auto text-xs text-tc-muted">{r.word_count.toLocaleString()} words</span>
                  </div>
                  <div className="text-xs text-tc-tertiary mt-0.5">{sourceLabel(r)}</div>
                  <div className="text-xs text-tc-muted">{when(r.updated_at)}</div>
                </button>
              </li>
            ))}
            {list.hasNextPage && (
              <li>
                <button
                  onClick={() => list.fetchNextPage()}
                  disabled={list.isFetchingNextPage}
                  className="w-full px-4 py-2 text-xs text-tc-accent hover:bg-tc-hover"
                >
                  {list.isFetchingNextPage ? "Loading…" : "Older revisions"}
                </button>
              </li>
            )}
            {list.isLoading && <li className="px-4 py-3 text-xs text-tc-muted">Loading…</li>}
          </ol>

          <div className="flex flex-col flex-1 min-w-0 min-h-0">
            <div className="flex flex-wrap items-center gap-2 px-4 py-2 border-b border-tc-subtle text-xs">
              <div className="flex rounded border border-tc-subtle overflow-hidden">
                {(["changes", "text"] as const).map((v) => (
                  <button
                    key={v}
                    onClick={() => setView(v)}
                    className={`px-2.5 py-1 ${view === v ? "bg-tc-hover text-tc-primary" : "text-tc-muted hover:text-tc-secondary"}`}
                  >
                    {v === "changes" ? "Changes" : "Full text"}
                  </button>
                ))}
              </div>
              {view === "changes" && (
                <>
                  <label className="flex items-center gap-1 text-tc-muted">
                    against
                    <select
                      value={typeof compare === "number" ? String(compare) : compare}
                      onChange={(e) => {
                        const v = e.target.value;
                        setCompare(v === "previous" || v === "current" ? v : Number(v));
                      }}
                      className="min-w-0 bg-tc-input border border-tc-input rounded px-1.5 py-0.5 text-tc-secondary"
                    >
                      <option value="previous">the revision before</option>
                      <option value="current">the current text</option>
                      {items
                        .filter((r) => r.revision !== selected)
                        .map((r) => (
                          <option key={r.revision} value={r.revision}>
                            revision #{r.revision}
                          </option>
                        ))}
                    </select>
                  </label>
                  <button
                    onClick={() => setLayout(layout === "inline" ? "side" : "inline")}
                    className="hidden md:flex items-center gap-1 px-2 py-1 rounded text-tc-muted hover:text-tc-secondary hover:bg-tc-hover"
                    title={layout === "inline" ? "Side by side" : "Inline"}
                  >
                    {layout === "inline" ? <Columns2 size={13} /> : <Rows3 size={13} />}
                    {layout === "inline" ? "Side by side" : "Inline"}
                  </button>
                  {stats && (
                    <span className="text-tc-muted">
                      <span className="text-tc-success">+{stats.added}</span>{" "}
                      <span className="text-tc-error">−{stats.removed}</span> words
                    </span>
                  )}
                </>
              )}
              <div className="ml-auto flex items-center gap-1">
                {selectedSummary && (
                  <button
                    onClick={() => pin.mutate(selectedSummary)}
                    className="flex items-center gap-1 px-2 py-1 rounded text-tc-muted hover:text-tc-secondary hover:bg-tc-hover"
                    title={selectedSummary.pinned ? "Unpin: it can be pruned again" : "Pin: never pruned"}
                  >
                    {selectedSummary.pinned ? <PinOff size={13} /> : <Pin size={13} />}
                    {selectedSummary.pinned ? "Unpin" : "Pin"}
                  </button>
                )}
                <button
                  onClick={handleRestore}
                  disabled={!selectedSummary || isCurrent || !!lockLevel || restore.isPending}
                  className="flex items-center gap-1 px-2.5 py-1 rounded bg-tc-accent hover:bg-tc-accent-hover text-tc-primary disabled:opacity-40 disabled:cursor-not-allowed"
                  title={lockLevel ? `Unlock the ${lockLevel} to restore` : isCurrent ? "This is the current text" : "Restore this revision"}
                >
                  <RotateCcw size={13} />
                  {restore.isPending ? "Restoring…" : "Restore"}
                </button>
              </div>
            </div>
            {error && (
              <div className="mx-4 mt-2 px-3 py-2 rounded bg-tc-error-subtle text-xs text-tc-error">{error}</div>
            )}

            <div className="flex-1 min-h-0 overflow-y-auto px-4 py-3">
              {detail.isLoading && <p className="text-sm text-tc-muted">Loading…</p>}
              {detail.data && view === "text" && (
                <pre className="whitespace-pre-wrap break-words font-serif text-sm leading-relaxed text-tc-secondary">
                  {detail.data.content || <span className="text-tc-muted italic">(empty)</span>}
                </pre>
              )}
              {detail.data && view === "changes" && compareRevision === null && (
                <p className="text-sm text-tc-muted">
                  This is the oldest revision kept, so there is nothing before it to compare with.
                </p>
              )}
              {detail.data && view === "changes" && compareRevision === selected && (
                <p className="text-sm text-tc-muted">This is the current text; pick another revision to compare.</p>
              )}
              {view === "changes" && segments && (
                <DiffView segments={segments} layout={layout} />
              )}
              {view === "changes" && compareRevision !== null && compareRevision !== selected && !segments && (
                <p className="text-sm text-tc-muted">Comparing…</p>
              )}
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}

function DiffView({ segments, layout }: { segments: DiffSegment[]; layout: "inline" | "side" }) {
  const del = "bg-tc-error-subtle text-tc-error line-through decoration-1";
  const ins = "bg-tc-success-subtle text-tc-success underline decoration-1 underline-offset-2";
  const text = "whitespace-pre-wrap break-words font-serif text-sm leading-relaxed text-tc-secondary";
  if (segments.every((s) => s.op === "equal")) {
    return <p className="text-sm text-tc-muted">No changes between these revisions.</p>;
  }
  if (layout === "side") {
    return (
      <div className="grid grid-cols-2 gap-4">
        <div className={text}>
          {segments.filter((s) => s.op !== "insert").map((s, i) => (
            <span key={i} className={s.op === "delete" ? del : undefined}>{s.text}</span>
          ))}
        </div>
        <div className={text}>
          {segments.filter((s) => s.op !== "delete").map((s, i) => (
            <span key={i} className={s.op === "insert" ? ins : undefined}>{s.text}</span>
          ))}
        </div>
      </div>
    );
  }
  return (
    <div className={text}>
      {segments.map((s, i) => (
        <span key={i} className={s.op === "delete" ? del : s.op === "insert" ? ins : undefined}>
          {s.text}
        </span>
      ))}
    </div>
  );
}
