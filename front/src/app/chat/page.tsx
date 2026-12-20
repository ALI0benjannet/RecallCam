"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { FlaskConical } from "lucide-react";
import { useAuth } from "@/components/auth-provider";
import { LoadError, LoadingRows, notifyError, PageHeading } from "@/components/feedback";
import { ConversationTurn } from "@/components/investigation/conversation-turn";
import { EvidencePanel, type ClipSelection } from "@/components/investigation/evidence-panel";
import { QuestionForm } from "@/components/investigation/question-form";
import { useReviews } from "@/components/investigation/review";
import { Button } from "@/components/ui/button";
import { api, errorMessage } from "@/lib/api-client";
import {
  ask,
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

  useEffect(() => () => running.current?.abort(), []);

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
    setBusy(true);
    setQuestion("");
    setLiveTurns((turns) => [
      ...turns,
      { id, question: text, step: null, outcome: null, tools: [], draft: null },
    ]);
    let outcome: Outcome;
    try {
      outcome = await ask(text, purpose, limits, {
        signal: controller.signal,
        onStep: (step, language) =>
          change((turn) => ({ step, language: language ?? turn.language ?? null })),
        onTool: (card) =>
          change((turn) => {
            const tools = turn.tools ?? [];
            const known = tools.some((item) => item.call_id === card.call_id);
            return {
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
        onReset: (version) => change(() => ({ draft: { version, text: "" } })),
      });
      if (outcome.type === "error") notifyError(new Error(outcome.message));
    } catch (error) {
      if (controller.signal.aborted) outcome = { type: "stopped" };
      else {
        outcome = { type: "error", message: errorMessage(error) };
        notifyError(error);
      }
    }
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
  function selectClip(turnId: string, clipId: string) {
    setActiveTurn(turnId);
    setSelection((previous) => ({ turnId, clipId, request: (previous?.request ?? 0) + 1 }));
  }

  const turns = sample ? sampleTurns : liveTurns;
  const active = turns.find((turn) => turn.id === activeTurn);
  const result = active?.outcome?.type === "answer" ? active.outcome : null;
  return (
    <>
      <PageHeading
        title="Investigate"
        description="Ask about the recordings, then play the moments that support the answer."
        action={
          !sample && !busy && liveTurns.length > 0 ? (
            <Button
              variant="outline"
              onClick={() => {
                setLiveTurns([]);
                showSample(false);
              }}
            >
              New investigation
            </Button>
          ) : undefined
        }
      />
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
      <div className="grid items-start gap-6 xl:grid-cols-[minmax(0,1fr)_minmax(400px,480px)]">
        <section
          aria-label="Conversation"
          className="panel flex min-w-0 flex-col xl:h-[calc(100dvh-15rem)] xl:min-h-[600px]"
        >
          <div className="min-h-0 flex-1 divide-y overflow-y-auto">
            {turns.map((turn) => (
              <ConversationTurn
                key={turn.id}
                turn={turn}
                active={turn.id === activeTurn}
                selectedClip={selection?.turnId === turn.id ? selection.clipId : null}
                onClip={(clipId) => selectClip(turn.id, clipId)}
                onShowEvidence={() => {
                  setActiveTurn(turn.id);
                  setSelection(null);
                }}
                onRetry={sample ? undefined : () => setQuestion(turn.question)}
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
                <div className="empty-state h-full">
                  <h2 className="text-lg font-semibold tracking-[-0.02em]">
                    {status.available
                      ? "Ask your first question"
                      : "Questions are not available yet"}
                  </h2>
                  <p className="mt-2 max-w-md text-sm leading-6 text-muted-foreground">
                    {status.available
                      ? "Describe what you are looking for: clothing, an object, an action or a time."
                      : status.message}
                  </p>
                  <div className="mt-5 flex flex-wrap justify-center gap-3">
                    <Button variant="outline" onClick={() => showSample(true)}>
                      View a sample investigation
                    </Button>
                    {!status.available && (
                      <Button asChild variant="ghost">
                        <Link href="/library">Open the library</Link>
                      </Button>
                    )}
                  </div>
                </div>
              ))}
          </div>
          {/* Hidden, not removed: the chosen camera and period survive a look at the sample. */}
          <div hidden={sample} className="shrink-0">
            <QuestionForm
              cameras={cameras}
              disabled={sample || !status?.available}
              busy={busy}
              question={question}
              onQuestion={setQuestion}
              onAsk={(text, purpose, limits) => void send(text, purpose, limits)}
              onStop={() => running.current?.abort()}
            />
          </div>
        </section>
        <EvidencePanel
          turnId={activeTurn}
          answer={result?.answer ?? null}
          recordings={result?.recordings ?? {}}
          selection={selection}
          sample={sample}
          review={result && !sample ? reviewOf(result.answer.query_id) : undefined}
          onClip={(clipId) => activeTurn && selectClip(activeTurn, clipId)}
        />
      </div>
    </>
  );
}
