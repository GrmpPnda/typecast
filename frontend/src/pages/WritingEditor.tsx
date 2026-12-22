import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { useParams, Link, useBlocker } from "react-router-dom";
import { ArrowLeft, Save, StickyNote, X, ClipboardCopy, History, Lock } from "lucide-react";
import Markdown from "react-markdown";
import { getScene, updateScene } from "@/api/scenes";
import { newEditSession, saveRefusal } from "@/api/revisions";
import RevisionHistory from "@/components/RevisionHistory";
import { listImages } from "@/api/images";
import { listCodexEntries } from "@/api/codex";
import { listConfig } from "@/api/config";
import Editor from "@/components/Editor";
import type { EditorImage } from "@/components/Editor";
import { useState, useEffect, useRef, useCallback } from "react";
import { Scene } from "@/types";

export default function WritingEditor() {
  const { id: workId, sceneId } = useParams<{ id: string; sceneId: string }>();
  const queryClient = useQueryClient();
  const [content, setContent] = useState("");
  const [wordCount, setWordCount] = useState(0);
  const [saving, setSaving] = useState(false);
  const [dirty, setDirty] = useState(false);
  const [showNotes, setShowNotes] = useState(false);
  const [notes, setNotes] = useState("");
  const [sceneStatus, setSceneStatus] = useState<Scene["status"]>("draft");
  const debounceTimer = useRef<ReturnType<typeof setTimeout>>();
  const notesTimer = useRef<ReturnType<typeof setTimeout>>();
  // Autosave bookkeeping. `baseRevision` is the revision the text in the
  // editor was built on; each save sends it and advances it only once the
  // server confirms. Saves never overlap: one waiting behind another is sent
  // with the revision the first one produced.
  const baseRevision = useRef<number | null>(null);
  const editSession = useRef(newEditSession());
  const inFlight = useRef(false);
  const queued = useRef<string | null>(null);
  const [conflict, setConflict] = useState<number | null>(null);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [showHistory, setShowHistory] = useState(false);
  const conflictRef = useRef<number | null>(null);
  conflictRef.current = conflict;

  const { data: scene } = useQuery({
    queryKey: ["scene", sceneId],
    queryFn: () => getScene(sceneId!),
    enabled: !!sceneId,
  });

  const { data: workImages = [] } = useQuery({
    queryKey: ["images", workId],
    queryFn: () => listImages(workId!),
    enabled: !!workId,
  });

  const editorImages: EditorImage[] = workImages.map((img) => ({
    id: img.id,
    url: img.url,
    alt_text: img.alt_text,
    original_name: img.original_name,
  }));

  const { data: codexEntries = [] } = useQuery({
    queryKey: ["codex", { workId }],
    queryFn: () => listCodexEntries({ workId }),
    enabled: !!workId,
  });

  const { data: config = [] } = useQuery({
    queryKey: ["config"],
    queryFn: listConfig,
  });

  const customDictionary = codexEntries.map((e) => e.name);
  const globalSpellcheck = config.find((c) => c.key === "spellcheck_enabled")?.value !== "false";

  const send = useCallback(
    async (text: string, expected?: number) => {
      if (inFlight.current) {
        queued.current = text;
        return;
      }
      if (conflictRef.current !== null && expected === undefined) return; // wait for the author
      inFlight.current = true;
      setSaving(true);
      try {
        const saved = await updateScene(sceneId!, {
          content: text,
          expected_revision: expected ?? baseRevision.current ?? undefined,
          edit_session: editSession.current,
        });
        baseRevision.current = saved.content_revision;
        setConflict(null);
        setSaveError(null);
        queryClient.setQueryData(["scene", sceneId], saved);
        queryClient.invalidateQueries({ queryKey: ["revisions", "scene", sceneId] });
        if (queued.current === null) setDirty(false);
      } catch (err) {
        const refusal = saveRefusal(err);
        queued.current = null; // never retry over someone else's change
        if (refusal?.code === "REVISION_CONFLICT") setConflict(refusal.current);
        else if (refusal?.code === "CONTENT_LOCKED") {
          setSaveError(`This ${refusal.level} was locked, so your last changes were not saved. Copy them out, or unlock it and save again.`);
          queryClient.invalidateQueries({ queryKey: ["scene", sceneId] });
        } else setSaveError("Autosave failed. Your text is still here; it will retry on the next change.");
      } finally {
        inFlight.current = false;
        setSaving(false);
        const next = queued.current;
        queued.current = null;
        if (next !== null) void send(next);
      }
    },
    [sceneId, queryClient]
  );

  const notesMutation = useMutation({
    mutationFn: (newNotes: string) =>
      updateScene(sceneId!, { notes: newNotes }),
  });

  // Take the server's text only when there is nothing unsaved here, so a
  // refetch (window focus, another tab's save) never overwrites typing.
  const dirtyRef = useRef(false);
  const notesLoaded = useRef(false);
  dirtyRef.current = dirty;
  useEffect(() => {
    if (!scene) return;
    if (baseRevision.current === null || (!dirtyRef.current && scene.content_revision !== baseRevision.current)) {
      setContent(scene.content);
      setWordCount(scene.word_count);
      baseRevision.current = scene.content_revision;
    }
    // Notes autosave on their own; take them from the server once, on load.
    if (!notesLoaded.current) {
      setNotes(scene.notes);
      notesLoaded.current = true;
    }
    setSceneStatus(scene.status);
  }, [scene]);

  const countWords = useCallback((text: string) => {
    const stripped = text.replace(/[#*_~`>\-|]/g, "").trim();
    if (!stripped) return 0;
    return stripped.split(/\s+/).length;
  }, []);

  const handleChange = useCallback(
    (newContent: string) => {
      setContent(newContent);
      setWordCount(countWords(newContent));
      setDirty(true);

      if (debounceTimer.current) {
        clearTimeout(debounceTimer.current);
      }
      debounceTimer.current = setTimeout(() => {
        void send(newContent);
      }, 1500);
    },
    [send, countWords]
  );

  const handleSave = useCallback(() => {
    if (debounceTimer.current) clearTimeout(debounceTimer.current);
    void send(content);
  }, [send, content]);

  const saveMineOverIt = () => {
    if (conflict === null) return;
    editSession.current = newEditSession();
    void send(content, conflict);
  };

  const discardMine = () => {
    if (!confirm("Discard your edits and load the latest text?")) return;
    setConflict(null);
    setDirty(false);
    baseRevision.current = null; // take whatever the server has
    editSession.current = newEditSession();
    queryClient.invalidateQueries({ queryKey: ["scene", sceneId] });
  };

  const handleNotesChange = useCallback(
    (newNotes: string) => {
      setNotes(newNotes);
      if (notesTimer.current) clearTimeout(notesTimer.current);
      notesTimer.current = setTimeout(() => {
        notesMutation.mutate(newNotes);
      }, 1000);
    },
    [notesMutation]
  );

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key === "s") {
        e.preventDefault();
        handleSave();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [handleSave]);

  // Cancel pending saves only when leaving the page. This used to sit in the
  // effect above, which re-runs on every keystroke (handleSave depends on the
  // text), so each keystroke cancelled the autosave timer and autosave never
  // fired: only Save and Cmd+S saved.
  useEffect(
    () => () => {
      if (debounceTimer.current) clearTimeout(debounceTimer.current);
      if (notesTimer.current) clearTimeout(notesTimer.current);
    },
    []
  );

  useEffect(() => {
    if (!dirty) return;
    const onBeforeUnload = (e: BeforeUnloadEvent) => {
      e.preventDefault();
    };
    window.addEventListener("beforeunload", onBeforeUnload);
    return () => window.removeEventListener("beforeunload", onBeforeUnload);
  }, [dirty]);

  const blocker = useBlocker(dirty);

  useEffect(() => {
    if (blocker.state === "blocked") {
      if (window.confirm("You have unsaved changes. Leave without saving?")) {
        blocker.proceed();
      } else {
        blocker.reset();
      }
    }
  }, [blocker]);

  if (!scene) return null;
  const locked = !!scene.lock_level;

  const statusLabel = {
    outline: "Outline",
    draft: "Draft",
    revision: "Revision",
    final: "Final",
  };

  return (
    <div className="flex flex-col h-full">
      <header className="flex items-center justify-between px-6 py-3 border-b border-tc-default bg-tc-base/80 backdrop-blur shrink-0">
        <div className="flex items-center gap-4">
          <Link
            to={`/work/${workId}/chapter/${scene.chapter_id}`}
            className="text-tc-tertiary hover:text-tc-secondary transition-colors"
          >
            <ArrowLeft size={20} />
          </Link>
          <h1 className="font-medium text-tc-secondary">
            {scene.title || "Untitled Scene"}
          </h1>
          <span className="px-2 py-0.5 rounded text-xs bg-tc-hover text-tc-tertiary">
            {statusLabel[sceneStatus]}
          </span>
          {locked && (
            <span className="flex items-center gap-1 text-xs text-tc-warning">
              <Lock size={12} />
              {scene.lock_level === "scene" ? "Locked" : `${scene.lock_level} locked`}
            </span>
          )}
        </div>
        <div className="flex items-center gap-4 text-sm text-tc-muted">
          {saving && <span className="text-tc-accent">Saving...</span>}
          <span>{wordCount.toLocaleString()} words</span>
          <button
            onClick={handleSave}
            disabled={locked || (!dirty && !saving)}
            className={`flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-sm font-medium transition-colors ${
              dirty
                ? "bg-tc-accent hover:bg-tc-accent-hover text-tc-primary"
                : "bg-tc-overlay text-tc-muted"
            }`}
            title="Save (⌘S)"
          >
            <Save size={14} />
            Save
          </button>
          <button
            onClick={() => setShowHistory(true)}
            className="p-1.5 text-tc-muted hover:text-tc-secondary rounded transition-colors"
            title="History"
          >
            <History size={18} />
          </button>
          <button
            onClick={() => navigator.clipboard.writeText(content)}
            className="p-1.5 text-tc-muted hover:text-tc-secondary rounded transition-colors"
            title="Copy markdown"
          >
            <ClipboardCopy size={18} />
          </button>
          <button
            onClick={() => setShowNotes(!showNotes)}
            className={`p-1.5 rounded transition-colors ${
              showNotes ? "bg-tc-hover text-tc-secondary" : "text-tc-muted hover:text-tc-secondary"
            }`}
            title="Toggle Notes"
          >
            <StickyNote size={18} />
          </button>
        </div>
      </header>

      <div className="flex flex-1 overflow-hidden">
        <main className="flex-1 overflow-y-auto p-6 max-w-3xl mx-auto w-full">
          {conflict !== null && (
            <div className="mb-4 flex flex-wrap items-center gap-2 px-3 py-2 rounded-lg bg-tc-error-subtle border border-tc-error/40 text-xs">
              <span className="text-tc-error flex-1 min-w-0">
                This scene was changed somewhere else (now revision {conflict}). Autosave has
                stopped so nothing is overwritten; your text is still here.
              </span>
              <button onClick={() => setShowHistory(true)} className="px-2.5 py-1 rounded bg-tc-hover hover:bg-tc-active text-tc-secondary">
                Compare
              </button>
              <button onClick={saveMineOverIt} className="px-2.5 py-1 rounded bg-tc-accent hover:bg-tc-accent-hover text-tc-primary" title="The other version stays in the history">
                Save mine over it
              </button>
              <button onClick={discardMine} className="px-2.5 py-1 rounded text-tc-error hover:bg-tc-hover">
                Discard mine
              </button>
            </div>
          )}
          {saveError && (
            <div className="mb-4 px-3 py-2 rounded-lg bg-tc-error-subtle border border-tc-error/40 text-xs text-tc-error">
              {saveError}
            </div>
          )}
          {locked && !dirty ? (
            <div className="prose prose-invert prose-sm max-w-none px-4 py-3 md:px-6 md:py-4 text-tc-secondary">
              <p className="not-prose mb-4 text-xs text-tc-warning">
                {scene.lock_level === "scene"
                  ? "This scene is locked. Unlock it from the chapter page to edit."
                  : `This scene's ${scene.lock_level} is locked. Unlock the ${scene.lock_level} to edit.`}
              </p>
              <Markdown>{content}</Markdown>
            </div>
          ) : (
            <Editor
              content={content}
              onChange={handleChange}
              placeholder="Begin your scene..."
              images={editorImages}
              workId={workId}
              onImageUploaded={() => queryClient.invalidateQueries({ queryKey: ["images", workId] })}
              spellcheckEnabled={globalSpellcheck}
              customDictionary={customDictionary}
            />
          )}
        </main>
        {showHistory && (
          <RevisionHistory
            kind="scene"
            id={scene.id}
            title={scene.title || "Untitled Scene"}
            lockLevel={scene.lock_level}
            onClose={() => setShowHistory(false)}
            onRestored={() => {
              // A restore replaces the text; reload it unless there are edits here.
              if (!dirty) {
                baseRevision.current = null;
                queryClient.invalidateQueries({ queryKey: ["scene", sceneId] });
              }
            }}
          />
        )}

        {showNotes && (
          <aside className="w-80 border-l border-tc-default bg-tc-base flex flex-col shrink-0">
            <div className="flex items-center justify-between px-4 py-3 border-b border-tc-default">
              <span className="text-sm font-medium text-tc-secondary">Scene Notes</span>
              <button
                onClick={() => setShowNotes(false)}
                className="text-tc-muted hover:text-tc-secondary transition-colors"
              >
                <X size={16} />
              </button>
            </div>
            <textarea
              value={notes}
              onChange={(e) => handleNotesChange(e.target.value)}
              placeholder="Scene notes, reminders, research..."
              className="flex-1 p-4 bg-transparent text-sm text-tc-secondary placeholder-gray-600 resize-none focus:outline-none font-mono"
            />
          </aside>
        )}
      </div>
    </div>
  );
}
