"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { ArrowDown, FlaskConical, MessageSquareText, Plus } from "lucide-react";
import { useAuth } from "@/components/auth-provider";
import { LoadError, LoadingRows, notifyError } from "@/components/feedback";
import {
  InvestigationConversation,
  InvestigationWorkspace,
} from "@/components/investigation/workspace";
import { ConversationTurn } from "@/components/investigation/conversation-turn";
import {
  AdditionalEvidence,
  EvidencePanel,
  type ClipSelection,
} from "@/components/investigation/evidence-panel";
import { SearchContextDialog } from "@/components/investigation/search-context";
import {
  contextTimezone,
  emptySearchContext,
  type SearchContext,
} from "@/lib/investigation-context";
import { QuestionForm } from "@/components/investigation/question-form";
import { useReviews } from "@/components/investigation/review";
import { Button } from "@/components/ui/button";
import { api, errorMessage } from "@/lib/api-client";
import {
  ask,
  allClips,
  investigationStatus,
  type Limits,
  type Outcome,
  type Turn,
} from "@/lib/investigation";
import { sampleTurns } from "@/lib/sample-investigation";
import type { Camera } from "@/lib/types";

async function loadCameras() {
  const cameras: Camera[] = [];
  for (let page = 1; ; page += 1) {
    const result = await api.cameras(new URLSearchParams({ page: String(page), page_size: "100" }));
    cameras.push(...result.items);
    if (!result.items.length || cameras.length >= result.total) return cameras;
  }
}

export default function InvestigatePage() {
  const { user } = useAuth();
  const userId = user?.user_id;
  const [status, setStatus] = useState<{ available: boolean; message: string | null } | null>(null);
  const [loadError, setLoadError] = useState("");
  const [revision, setRevision] = useState(0);
  const [cameras, setCameras] = useState<Camera[]>([]);
  const [context, setContext] = useState<SearchContext>(() => ({ ...emptySearchContext }));
  const [contextOpen, setContextOpen] = useState(false);
  const [contextIssue, setContextIssue] = useState<{ field: string; message: string } | null>(null);
  const [following, setFollowing] = useState(true);
  const scrollArea = useRef<HTMLDivElement>(null);
  const pinned = useRef(true);
  const [question, setQuestion] = useState("");
  const [liveTurns, setLiveTurns] = useState<Turn[]>([]);
  const [sample, setSample] = useState(false);
  const [activeTurn, setActiveTurn] = useState<string | null>(null);
  const [selection, setSelection] = useState<ClipSelection | null>(null);
  const [busy, setBusy] = useState(false);
  const reviewOf = useReviews();
  const running = useRef<AbortController | null>(null);

  useEffect(() => {
    if (!userId) return;
    let current = true;
    setLoadError("");
    Promise.all([investigationStatus(), loadCameras()])
      .then(([state, items]) => {
        if (!current) return;
        setStatus(state);
        setCameras(items);
      })
      .catch((error: unknown) => {
        if (!current) return;
        setLoadError(errorMessage(error));
        notifyError(error);
      });
    return () => {
      current = false;
    };
  }, [userId, revision]);

  useEffect(() => {
    running.current?.abort();
    running.current = null;
    setBusy(false);
    setLiveTurns([]);
    setQuestion("");
    setContext({ ...emptySearchContext });
    setContextOpen(false);
    setContextIssue(null);
    setSample(false);
    setActiveTurn(null);
    setSelection(null);
    pinned.current = true;
    setFollowing(true);
  }, [userId]);
  useEffect(() => () => running.current?.abort(), []);
  useEffect(() => {
    if (scrollArea.current && sample) scrollArea.current.scrollTop = 0;
    else if (pinned.current && scrollArea.current)
      scrollArea.current.scrollTop = scrollArea.current.scrollHeight;
  }, [liveTurns, sample]);
  function jumpToLatest() {
    pinned.current = true;
    setFollowing(true);
    if (scrollArea.current) scrollArea.current.scrollTop = scrollArea.current.scrollHeight;
  }
  function focusContext(field: string, message: string) {
    setContextIssue({ field, message });
    setContextOpen(true);
  }

  async function send(text: string, purpose: string, limits: Limits) {
    if (running.current) return;
    const controller = new AbortController();
    running.current = controller;
    const id = crypto.randomUUID();
    const change = (next: (turn: Turn) => Partial<Turn>) =>
      setLiveTurns((turns) =>
        turns.map((turn) => (turn.id === id ? { ...turn, ...next(turn) } : turn)),
      );
    const update = (values: Partial<Turn>) => change(() => values);
    pinned.current = true;
    setFollowing(true);
    setBusy(true);
    setActiveTurn(id);
    setSelection(null);
    setQuestion("");
    setLiveTurns((turns) => [
      ...turns,
      {
        id,
        question: text,
        step: null,
        outcome: null,
        tools: [],
        activity: [],
        draft: null,
        context: { ...context },
      },
    ]);
    let outcome: Outcome;
    try {
      outcome = await ask(text, purpose, limits, {
        signal: controller.signal,
        onStep: (step, language) =>
          change((turn) => ({
            step,
            language: language ?? turn.language ?? null,
            activity: [
              ...(turn.activity ?? []),
              { id: crypto.randomUUID(), kind: "progress", step },
            ],
          })),
        onTool: (card) =>
          change((turn) => {
            const tools = turn.tools ?? [];
            const known = tools.some((item) => item.call_id === card.call_id);
            return {
              activity: [...(turn.activity ?? []), { id: crypto.randomUUID(), kind: "tool", card }],
              tools: known
                ? tools.map((item) => (item.call_id === card.call_id ? card : item))
                : [...tools, card],
            };
          }),
        onText: (version, delta) =>
          change(({ draft }) => {
            if (draft && version < draft.version) return {}; // withdrawn text arriving late
            const text = draft?.version === version ? draft.text + delta : delta;
            return { draft: { version, text } };
          }),
        onReset: (version) =>
          change((turn) => ({
            draft: { version, text: "" },
            activity: [...(turn.activity ?? []), { id: crypto.randomUUID(), kind: "reset" }],
          })),
      });
      if (outcome.type === "error") notifyError(new Error(outcome.message));
    } catch (error) {
      if (controller.signal.aborted) outcome = { type: "stopped" };
      else {
        outcome = { type: "error", message: errorMessage(error) };
        notifyError(error);
      }
    }
    if (running.current !== controller) return;
    running.current = null;
    setBusy(false);
    update({ outcome });
    if (outcome.type === "answer") {
      setActiveTurn(id);
      setSelection(null);
    }
  }

  function showSample(on: boolean) {
    setSample(on);
    setSelection(null);
    setActiveTurn(on ? sampleTurns[0].id : null);
  }
  function selectClip(turnId: string, clipId: string, time?: number) {
    setActiveTurn(turnId);
    setSelection((previous) => ({ turnId, clipId, time, request: (previous?.request ?? 0) + 1 }));
  }

  const turns = sample ? sampleTurns : liveTurns;
  const active = turns.find((turn) => turn.id === activeTurn);
  const result = active?.outcome?.type === "answer" ? active.outcome : null;
  const hasEvidence = !busy && !!result && allClips(result.answer).length > 0;
  return (
    <>
      <div className="mb-5 flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold tracking-[-0.035em]">Investigate</h1>
          <p className="mt-1 text-xs leading-5 text-muted-foreground">
            Ask about your recordings. Follow the evidence.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <SearchContextDialog
            cameras={cameras}
            value={context}
            onChange={(value) => {
              setContext(value);
              setContextIssue(null);
            }}
            disabled={sample || busy || !status?.available}
            open={contextOpen}
            onOpenChange={(open) => {
              setContextOpen(open);
              if (!open) setContextIssue(null);
            }}
            issue={contextIssue}
          />
          <Button
            variant="outline"
            size="sm"
            disabled={busy || (!sample && !liveTurns.length)}
            onClick={() => {
              setLiveTurns([]);
              setQuestion("");
              showSample(false);
              pinned.current = true;
              setFollowing(true);
            }}
          >
            <Plus className="size-4" aria-hidden />
            New investigation
          </Button>
        </div>
      </div>
      <div
        className="mb-4 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground"
        aria-label="Current search context"
      >
        <span className="font-medium text-foreground">
          {sample
            ? "Sample investigation"
            : context.camera === "all"
              ? "All cameras"
              : (cameras.find((camera) => camera.camera_id === context.camera)?.name ??
                "Choose a camera")}
        </span>
        <span aria-hidden>·</span>
        <span>
          {context.from && context.until
            ? `${context.from.replace("T", " ")} – ${context.until.replace("T", " ")}`
            : context.from || context.until
              ? "Incomplete period"
              : "Any time"}
        </span>
        {!sample && contextTimezone(cameras, context.camera) && (
          <span>{contextTimezone(cameras, context.camera)}</span>
        )}
      </div>
      {sample && (
        <div
          role="status"
          className="mb-6 flex flex-wrap items-center gap-x-4 gap-y-3 rounded-xl border border-brand-amber/50 bg-card px-5 py-4"
        >
          <FlaskConical className="size-5 shrink-0 text-amber" strokeWidth={1.6} aria-hidden />
          <p className="min-w-0 flex-1 basis-64 text-sm leading-6">
            <strong className="font-semibold">Sample data.</strong> These questions, answers and
            times are invented to show the page. The video is a test pattern, not footage.
          </p>
          <Button variant="outline" size="sm" onClick={() => showSample(false)}>
            Leave sample
          </Button>
        </div>
      )}
      <InvestigationWorkspace
        evidence={
          hasEvidence ? (
            <EvidencePanel
              turnId={activeTurn}
              answer={result?.answer ?? null}
              recordings={result?.recordings ?? {}}
              selection={selection}
              sample={sample}
              separateAdditional
              review={result && !sample ? reviewOf(result.answer.query_id) : undefined}
              onClip={(clipId) => activeTurn && selectClip(activeTurn, clipId)}
            />
          ) : null
        }
        additional={
          hasEvidence ? (
            <AdditionalEvidence
              turnId={activeTurn}
              answer={result?.answer ?? null}
              recordings={result?.recordings ?? {}}
              selection={selection}
              onClip={(clipId) => activeTurn && selectClip(activeTurn, clipId)}
            />
          ) : null
        }
      >
        <InvestigationConversation label="Conversation">
          <div className="flex shrink-0 items-center justify-between gap-3 border-b px-5 py-3.5 sm:px-6">
            <span className="text-xs font-semibold">Conversation</span>
            <span className="flex items-center gap-2 text-[11px] text-muted-foreground">
              {busy && (
                <span className="status-dot animate-pulse text-primary motion-reduce:animate-none" />
              )}
              {busy ? "Responding" : "RecallCam assistant"}
            </span>
          </div>
          <div
            ref={scrollArea}
            className="min-h-0 flex-1 overflow-y-auto overscroll-contain"
            onScroll={(event) => {
              const el = event.currentTarget;
              const next = el.scrollHeight - el.clientHeight - el.scrollTop < 96;
              pinned.current = next;
              setFollowing(next);
            }}
          >
            {turns.map((turn) => (
              <ConversationTurn
                key={turn.id}
                turn={turn}
                active={turn.id === activeTurn}
                selectedClip={selection?.turnId === turn.id ? selection.clipId : null}
                onClip={(clipId, time) => selectClip(turn.id, clipId, time)}
                onShowEvidence={() => {
                  setActiveTurn(turn.id);
                  setSelection(null);
                }}
                onRetry={
                  sample || busy
                    ? undefined
                    : () => {
                        setQuestion(turn.question);
                        if (turn.context) setContext({ ...turn.context });
                        setContextIssue(null);
                      }
                }
                review={
                  !sample && turn.outcome?.type === "answer"
                    ? reviewOf(turn.outcome.answer.query_id)
                    : undefined
                }
              />
            ))}
            {!turns.length &&
              (loadError ? (
                <LoadError message={loadError} retry={() => setRevision((n) => n + 1)} />
              ) : !status ? (
                <LoadingRows label="Loading the investigation page" />
              ) : (
                <div className="flex h-full min-h-64 flex-col items-center justify-center px-6 py-10 text-center">
                  <MessageSquareText
                    className="mb-5 size-8 text-primary"
                    strokeWidth={1.4}
                    aria-hidden
                  />
                  <h2 className="text-xl font-semibold tracking-[-0.025em]">
                    {status.available
                      ? "What would you like to find?"
                      : "Connect your language model"}
                  </h2>
                  <p className="mt-3 max-w-sm text-sm leading-6 text-muted-foreground">
                    {status.available
                      ? "Set your search context, then ask about a person, an object, an action or a moment."
                      : status.message}
                  </p>
                  {status.available && (
                    <div className="mt-6 flex max-w-md flex-wrap justify-center gap-2">
                      {["Find someone wearing a red jacket", "Summarize activity this morning"].map(
                        (text) => (
                          <button
                            type="button"
                            key={text}
                            onClick={() => setQuestion(text)}
                            className="rounded-full border px-3 py-2 text-xs transition-colors hover:bg-muted"
                          >
                            {text}
                          </button>
                        ),
                      )}
                    </div>
                  )}
                  <div className="mt-6 flex items-center gap-4">
                    <button
                      type="button"
                      className="subtle-link text-xs"
                      onClick={() => showSample(true)}
                    >
                      View a sample investigation
                    </button>
                    {!status.available && (
                      <Link href="/library" className="subtle-link text-xs">
                        Open library
                      </Link>
                    )}
                  </div>
                </div>
              ))}
          </div>
          {!following && turns.length > 0 && (
            <div className="relative z-10 flex h-0 justify-center">
              <Button
                variant="outline"
                size="sm"
                className="absolute bottom-2 rounded-full bg-card"
                onClick={jumpToLatest}
              >
                <ArrowDown className="size-3.5" aria-hidden />
                Latest response
              </Button>
            </div>
          )}
          <div hidden={sample} className="shrink-0">
            <QuestionForm
              cameras={cameras}
              context={context}
              disabled={!status?.available}
              busy={busy}
              question={question}
              onQuestion={setQuestion}
              onPurpose={(purpose) => setContext((value) => ({ ...value, purpose }))}
              onAsk={(text, purpose, limits) => void send(text, purpose, limits)}
              onStop={() => running.current?.abort()}
              onContextIssue={focusContext}
            />
          </div>
        </InvestigationConversation>
      </InvestigationWorkspace>
    </>
  );
}
