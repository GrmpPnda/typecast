import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { useParams, Link } from "react-router-dom";
import { ArrowLeft, Save, BookOpenCheck, History, Lock } from "lucide-react";
import { getSection, updateSection } from "@/api/sections";
import { newEditSession, saveRefusal } from "@/api/revisions";
import RevisionHistory from "@/components/RevisionHistory";
import { getWork } from "@/api/works";
import { listImages } from "@/api/images";
import { useState, useRef, useCallback, useEffect } from "react";
import Markdown from "react-markdown";
import Editor from "@/components/Editor";
import type { EditorImage } from "@/components/Editor";

export default function SectionView() {
  const { id, sectionId } = useParams<{ id: string; sectionId: string }>();
  const queryClient = useQueryClient();
  const [editing, setEditing] = useState(false);
  const [editContent, setEditContent] = useState("");
  const [dirty, setDirty] = useState(false);
  const contentInitialized = useRef(false);
  const [baseRevision, setBaseRevision] = useState(0);
  const [conflict, setConflict] = useState<number | null>(null);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [showHistory, setShowHistory] = useState(false);
  const editSession = useRef(newEditSession());

  const { data: work } = useQuery({
    queryKey: ["work", id],
    queryFn: () => getWork(id!),
    enabled: !!id,
  });

  const { data: section } = useQuery({
    queryKey: ["section", sectionId],
    queryFn: () => getSection(sectionId!),
    enabled: !!sectionId,
  });

  const { data: workImages = [] } = useQuery({
    queryKey: ["images", id],
    queryFn: () => listImages(id!),
    enabled: !!id,
  });

  const editorImages: EditorImage[] = workImages.map((img) => ({
    id: img.id,
    url: img.url,
    alt_text: img.alt_text,
    original_name: img.original_name,
  }));

  if (section && !contentInitialized.current) {
    setEditContent(section.content);
    contentInitialized.current = true;
  }

  useEffect(() => {
    contentInitialized.current = false;
  }, [sectionId]);

  const saveMutation = useMutation({
    mutationFn: ({ content, expected }: { content: string; expected: number }) =>
      updateSection(sectionId!, { content, expected_revision: expected, edit_session: editSession.current }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["section", sectionId] });
      queryClient.invalidateQueries({ queryKey: ["revisions", "section", sectionId] });
      setConflict(null);
      setSaveError(null);
      setDirty(false);
      setEditing(false);
    },
    onError: (err) => {
      const refusal = saveRefusal(err);
      if (refusal?.code === "REVISION_CONFLICT") setConflict(refusal.current);
      else if (refusal?.code === "CONTENT_LOCKED") {
        setSaveError("This work was locked. Unlock it to save; your text is still here.");
        queryClient.invalidateQueries({ queryKey: ["section", sectionId] });
      } else setSaveError("Save failed. Your text is still here; try again.");
    },
  });

  const locked = !!section?.lock_level;

  const handleEdit = useCallback(() => {
    if (section && !section.lock_level) {
      setEditContent(section.content);
      setBaseRevision(section.content_revision);
      editSession.current = newEditSession();
      setConflict(null);
      setSaveError(null);
      setDirty(false);
      setEditing(true);
    }
  }, [section]);

  const handleCancel = useCallback(() => {
    if (dirty && !confirm("Discard unsaved changes?")) return;
    setEditing(false);
    setDirty(false);
  }, [dirty]);

  const handleChange = useCallback((newContent: string) => {
    setEditContent(newContent);
    setDirty(true);
  }, []);

  if (!section || !work) return null;

  const label =
    section.title ||
    section.section_type
      .replace(/_/g, " ")
      .replace(/\b\w/g, (c) => c.toUpperCase());

  return (
    <div className="p-8 max-w-4xl mx-auto">
      <Link
        to={`/work/${id}`}
        className="inline-flex items-center gap-2 text-tc-tertiary hover:text-tc-secondary mb-6 text-sm"
      >
        <ArrowLeft size={16} />
        Back to Work
      </Link>

      <div className="flex items-center justify-between mb-8">
        <div>
          <p className="text-sm text-tc-muted mb-0.5">
            {section.placement === "front_matter" ? "Front Matter" : "Back Matter"}
          </p>
          <h1 className="flex items-center gap-2 text-2xl font-bold">
            {label}
            {locked && (
              <span className="flex items-center gap-1 text-xs font-normal text-tc-warning" title="Unlock the work to edit">
                <Lock size={12} /> work locked
              </span>
            )}
          </h1>
        </div>
        <div className="flex items-center gap-2">
          <Link
            to={`/work/${id}/read`}
            className="flex items-center gap-2 px-3 py-2 bg-tc-overlay hover:bg-tc-hover text-tc-tertiary hover:text-tc-secondary rounded-lg text-sm transition-colors"
            title="Read"
          >
            <BookOpenCheck size={16} />
          </Link>
          <button
            onClick={() => setShowHistory(true)}
            className="flex items-center gap-2 px-3 py-2 bg-tc-overlay hover:bg-tc-hover text-tc-tertiary hover:text-tc-secondary rounded-lg text-sm transition-colors"
            title="History"
          >
            <History size={16} />
          </button>
          {editing && (
            <button
              onClick={() => saveMutation.mutate({ content: editContent, expected: baseRevision })}
              disabled={!dirty || saveMutation.isPending}
              className={`flex items-center gap-2 px-4 py-2 rounded-lg text-sm font-medium transition-colors ${
                dirty
                  ? "bg-tc-accent hover:bg-tc-accent-hover text-tc-primary"
                  : "bg-tc-hover text-tc-muted"
              }`}
            >
              <Save size={14} />
              {saveMutation.isPending ? "Saving..." : "Save"}
            </button>
          )}
        </div>
      </div>

      <div className="relative p-5 bg-tc-overlay/50 rounded-lg border border-tc-subtle/50">
        <div className="flex items-center justify-between mb-3">
          <span className="text-xs text-tc-muted font-medium">Content</span>
          {!editing && !locked && (
            <button
              onClick={handleEdit}
              className="text-xs text-tc-muted hover:text-tc-secondary transition-colors"
            >
              Edit
            </button>
          )}
          {editing && (
            <button
              onClick={handleCancel}
              className="text-xs text-tc-muted hover:text-tc-secondary transition-colors"
            >
              Cancel
            </button>
          )}
        </div>

        {editing && conflict !== null && (
          <div className="mb-3 flex flex-wrap items-center gap-2 px-3 py-2 rounded-lg bg-tc-error-subtle border border-tc-error/40 text-xs">
            <span className="text-tc-error flex-1 min-w-0">
              This section was changed somewhere else (now revision {conflict}). Your text is still here.
            </span>
            <button onClick={() => setShowHistory(true)} className="px-2.5 py-1 rounded bg-tc-hover hover:bg-tc-active text-tc-secondary">
              Compare
            </button>
            <button
              onClick={() => {
                editSession.current = newEditSession();
                saveMutation.mutate({ content: editContent, expected: conflict });
              }}
              className="px-2.5 py-1 rounded bg-tc-accent hover:bg-tc-accent-hover text-tc-primary"
            >
              Save mine over it
            </button>
          </div>
        )}
        {editing && saveError && (
          <div className="mb-3 px-3 py-2 rounded-lg bg-tc-error-subtle text-xs text-tc-error">{saveError}</div>
        )}
        {editing ? (
          <Editor
            content={editContent}
            onChange={handleChange}
            placeholder="Write section content..."
            images={editorImages}
            workId={id}
            onImageUploaded={() => queryClient.invalidateQueries({ queryKey: ["images", id] })}
          />
        ) : (
          <div
            className={`prose prose-invert prose-sm max-w-none text-tc-secondary leading-relaxed ${locked ? "" : "cursor-text"}`}
            onClick={handleEdit}
          >
            {section.content ? (
              <Markdown>{section.content}</Markdown>
            ) : (
              <p className="text-tc-muted italic">
                {locked ? "No content" : "No content yet — click to write"}
              </p>
            )}
          </div>
        )}
      </div>
      {showHistory && (
        <RevisionHistory
          kind="section"
          id={section.id}
          title={label}
          lockLevel={section.lock_level}
          onClose={() => setShowHistory(false)}
          onRestored={() => queryClient.invalidateQueries({ queryKey: ["section", sectionId] })}
        />
      )}
    </div>
  );
}
