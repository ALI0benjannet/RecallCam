"use client";

import { LoaderCircle, Sparkles } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";

import { LoadError, LoadingRows, notifyError } from "@/components/feedback";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { ApiError, api, errorMessage } from "@/lib/api-client";
import { sceneActions } from "@/lib/scene-reference";
import type { SceneDraft, SceneReference, Video } from "@/lib/types";

type Props = {
  cameraId: string;
  editable: boolean;
  recording?: Video;
  hasRecordings: boolean;
};

export function SceneReferenceEditor({ cameraId, editable, recording, hasRecordings }: Props) {
  const [saved, setSaved] = useState<SceneReference>();
  const [text, setText] = useState("");
  const [draft, setDraft] = useState<{ videoId: string; result: SceneDraft }>();
  const [error, setError] = useState("");
  const [conflict, setConflict] = useState(false);
  const [pending, setPending] = useState<"load" | "generate" | "save" | null>("load");
  const generation = useRef<AbortController | null>(null);
  const input = useRef<HTMLTextAreaElement>(null);
  const videoId = recording?.video_id;

  function accept(value: SceneReference) {
    setSaved(value);
    setText(value.description ?? "");
    setDraft(undefined);
    setConflict(false);
    setError("");
  }

  const load = useCallback(
    async (signal?: AbortSignal) => {
      setPending("load");
      setError("");
      try {
        const current = await api.sceneReference(cameraId, signal);
        if (!signal?.aborted) accept(current);
      } catch (err) {
        if (!signal?.aborted) setError(errorMessage(err));
      } finally {
        if (!signal?.aborted) setPending(null);
      }
    },
    [cameraId],
  );

  useEffect(() => {
    const controller = new AbortController();
    void load(controller.signal);
    return () => controller.abort();
  }, [load]);

  useEffect(() => {
    return () => generation.current?.abort();
  }, [videoId]);

  const actions = sceneActions(saved?.description, text, editable, videoId, pending, conflict);
  useEffect(() => {
    if (!actions.dirty) return;
    const warn = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [actions.dirty]);

  async function generate() {
    if (!videoId || actions.disabled) return;
    const controller = new AbortController();
    generation.current = controller;
    setPending("generate");
    setError("");
    try {
      const result = await api.generateScene(cameraId, videoId, controller.signal);
      if (controller.signal.aborted) return;
      setDraft({ videoId, result });
      setText(result.description);
      toast.success("Draft generated. Review it before saving.");
      requestAnimationFrame(() => input.current?.focus());
    } catch (err) {
      if (controller.signal.aborted) return;
      setError(errorMessage(err));
      notifyError(err);
    } finally {
      setPending(null);
      generation.current = null;
    }
  }

  async function save() {
    if (!saved || !videoId || !actions.canSave) return;
    setPending("save");
    setError("");
    try {
      const result = actions.clearing
        ? await api.clearScene(cameraId, saved.version)
        : await api.saveScene(cameraId, {
            reference_video_id: videoId,
            base_version: saved.version,
            description: text.trim(),
            draft: draft?.videoId === videoId ? draft.result : null,
          });
      accept(result);
      toast.success(result.description ? "Scene reference saved." : "Scene reference cleared.");
    } catch (err) {
      setError(errorMessage(err));
      setConflict(err instanceof ApiError && err.status === 409);
      notifyError(err);
    } finally {
      setPending(null);
    }
  }

  return (
    <section className="panel mt-6 min-w-0 p-5" aria-labelledby="scene-title">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <h2 id="scene-title" className="panel-title">
            Scene reference
          </h2>
          <p className="panel-description max-w-prose" id="scene-help">
            Describe the fixed surroundings so AI can focus on activity and visible changes in
            future captions.
          </p>
        </div>
        {editable && (
          <Button variant="outline" disabled={actions.disabled} onClick={generate}>
            {pending === "generate" ? (
              <LoaderCircle className="animate-spin motion-reduce:animate-none" />
            ) : (
              <Sparkles />
            )}
            {pending === "generate"
              ? "Generating…"
              : text.trim()
                ? "Regenerate with AI"
                : "Generate with AI"}
          </Button>
        )}
      </div>
      {pending === "load" ? (
        <LoadingRows label="Loading scene reference" />
      ) : !saved ? (
        <LoadError message={error} retry={() => void load()} />
      ) : (
        <div className="mt-4 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <Label htmlFor="scene-description">Scene description</Label>
            <span className="text-xs text-muted-foreground" role="status">
              {saved.description ? `Configured · Version ${saved.version}` : "No saved reference"}
              {actions.dirty && " · Unsaved changes"}
            </span>
          </div>
          <Textarea
            ref={input}
            id="scene-description"
            aria-describedby="scene-help scene-note"
            value={text}
            readOnly={!editable}
            disabled={editable && actions.disabled}
            onChange={(event) => {
              setText(event.target.value);
              setError("");
            }}
            placeholder={
              editable && recording
                ? "Describe the layout, entrances and fixed landmarks."
                : undefined
            }
            maxLength={2000}
            className="min-h-32 max-h-80 resize-y leading-6"
          />
          <p id="scene-note" className="text-xs leading-5 text-muted-foreground">
            {!hasRecordings
              ? "Upload a recording with a preview before describing this scene."
              : !recording && editable
                ? "Choose an available reference recording above to edit this scene."
                : pending === "generate"
                  ? "Preparing samples from the selected reference recording…"
                  : actions.clearing
                    ? "Clearing restores standard captions for future jobs."
                    : draft
                      ? "Review the draft for accuracy and remove any personal details before saving."
                      : editable
                        ? "AI uses samples from the selected reference recording. Omit people and personal details."
                        : "Only administrators can edit the scene reference."}
          </p>
          {error && (
            <p role="alert" className="text-sm text-destructive">
              {error}
            </p>
          )}
          {editable && (
            <div className="flex flex-wrap items-center gap-2">
              {conflict ? (
                <Button variant="outline" onClick={() => void load()}>
                  Reload saved reference
                </Button>
              ) : (
                <>
                  <Button
                    variant="ghost"
                    disabled={actions.disabled || !text}
                    onClick={() => {
                      setText("");
                      setDraft(undefined);
                      setError("");
                    }}
                  >
                    Clear
                  </Button>
                  {actions.dirty && (
                    <Button variant="outline" disabled={!!pending} onClick={() => accept(saved)}>
                      Discard changes
                    </Button>
                  )}
                  <Button className="ml-auto" disabled={!actions.canSave} onClick={save}>
                    {pending === "save"
                      ? "Saving…"
                      : actions.clearing
                        ? "Confirm clear"
                        : "Save reference"}
                  </Button>
                </>
              )}
            </div>
          )}
        </div>
      )}
    </section>
  );
}
