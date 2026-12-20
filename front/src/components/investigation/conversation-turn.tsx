"use client";

import { useEffect, useRef } from "react";
import { Check, LoaderCircle, Minus, X } from "lucide-react";
import { cn } from "cn";
import { VerdictButtons, type Review } from "@/components/investigation/review";
import { Button } from "@/components/ui/button";
import {
  allClips,
  citationNumbers,
  formatClock,
  stepLabels,
  type Answer,
  toolText,
  type Draft,
  type Language,
  type Outcome,
  type ToolCard,
  type Turn,
} from "@/lib/investigation";

const notes: Partial<Record<Answer["status"], string>> = {
  NOT_FOUND: "This does not prove that nothing happened. Review the closest clips found.",
  EVIDENCE_ONLY: "No checked answer could be written. Review the clips yourself.",
  FAILED: "No checked answer could be written.",
};

function AnswerText({
  answer,
  timeZone,
  selectedClip,
  onClip,
}: {
  answer: Answer;
  timeZone: (videoId: string) => string;
  selectedClip: string | null;
  onClip: (clipId: string) => void;
}) {
  const numbers = citationNumbers(answer);
  const clips = new Map(answer.citations.map((clip) => [clip.id, clip]));
  return (
    <div lang={answer.plan.language} className="max-w-[68ch] space-y-3 text-sm leading-7">
      {answer.text
        .split(/\n+/)
        .filter((line) => line.trim())
        .map((line, index) => (
          <p key={index} dir="auto">
            {line.split(/(\[c\d+\])/).map((part, position) => {
              const clip = clips.get(/^\[(c\d+)\]$/.exec(part)?.[1] ?? "");
              if (!clip) return part;
              const time = formatClock(clip.t_start_abs, timeZone(clip.video_id));
              return (
                <button
                  key={position}
                  type="button"
                  aria-label={`Play evidence ${numbers.get(clip.id)}, from ${time}`}
                  title={`Play from ${time}`}
                  aria-pressed={selectedClip === clip.id}
                  onClick={() => onClip(clip.id)}
                  className={cn(
                    "mx-0.5 inline-grid h-6 min-w-6 place-items-center rounded-md px-1.5 align-baseline text-xs font-semibold tabular-nums transition-[background-color,color,transform] duration-150 active:scale-[0.97]",
                    selectedClip === clip.id
                      ? "bg-primary text-primary-foreground"
                      : "bg-sage text-sage-foreground hover:bg-highlight",
                  )}
                >
                  {numbers.get(clip.id)}
                </button>
              );
            })}
          </p>
        ))}
    </div>
  );
}

const toolIcons = {
  running: <LoaderCircle className="size-3 animate-spin motion-reduce:animate-none" />,
  completed: <Check className="size-3" />,
  failed: <X className="size-3" />,
  cancelled: <Minus className="size-3" />,
};
/** What the server looked up. Only a key is sent; arguments and results stay on the server. */
function ToolCards({ tools, language }: { tools: ToolCard[]; language: Language }) {
  if (!tools.length) return null;
  const text = toolText[language];
  return (
    <ul lang={language} dir="auto" className="flex flex-wrap gap-1.5" aria-label="Lookups">
      {tools.map((tool) => (
        <li
          key={tool.call_id}
          className={cn(
            "tool-pill",
            tool.state === "running" && "bg-sage text-sage-foreground",
            tool.state === "failed" && "text-destructive",
          )}
        >
          {toolIcons[tool.state]}
          <span>{text.labels[tool.tool] ?? text.labels.other}</span>
          <span className="sr-only">, {text.states[tool.state]}</span>
          {tool.state === "completed" && (
            <span className="tabular-nums text-muted-foreground/80">
              · {text.found(tool.found ?? 0)}
            </span>
          )}
        </li>
      ))}
    </ul>
  );
}

/** Checked text received so far. Markers show their number; they play once the answer ends. */
function DraftText({ draft, incomplete }: { draft: Draft; incomplete: boolean }) {
  const ids = [...new Set([...draft.text.matchAll(/\[(c\d+)\]/g)].map((match) => match[1]))];
  return (
    <div
      dir="auto"
      aria-busy={!incomplete}
      className={cn(
        "max-w-[68ch] space-y-3 text-sm leading-7",
        incomplete && "text-muted-foreground",
      )}
    >
      {draft.text
        .split(/\n+/)
        .filter((line) => line.trim())
        .map((line, index) => (
          <p key={index} dir="auto">
            {line.split(/(\[c\d+\])/).map((part, position) => {
              const id = /^\[(c\d+)\]$/.exec(part)?.[1];
              if (!id) return part;
              return (
                <span
                  key={position}
                  className="mx-0.5 inline-grid h-6 min-w-6 place-items-center rounded-md bg-muted px-1.5 align-baseline text-xs font-semibold tabular-nums text-muted-foreground"
                >
                  {ids.indexOf(id) + 1}
                </span>
              );
            })}
          </p>
        ))}
      {incomplete && (
        <p className="text-xs leading-5">Incomplete answer: it was not finished and checked.</p>
      )}
    </div>
  );
}

function Unanswered({ outcome, onRetry }: { outcome: Outcome; onRetry?: () => void }) {
  const text =
    outcome.type === "rejection"
      ? outcome.rejection.message
      : outcome.type === "error"
        ? outcome.message
        : outcome.type === "stopped"
          ? (outcome.message ?? "You stopped this question.")
          : "";
  return (
    <div>
      <p
        dir="auto"
        className={cn(
          "max-w-[68ch] text-sm leading-7",
          outcome.type === "error" && "text-destructive",
        )}
      >
        {text}
      </p>
      {onRetry && (
        <Button variant="outline" size="sm" className="mt-3" onClick={onRetry}>
          Edit and ask again
        </Button>
      )}
    </div>
  );
}

export function ConversationTurn({
  turn,
  active,
  selectedClip,
  onClip,
  onShowEvidence,
  onRetry,
  review,
  evidenceRemoved,
}: {
  turn: Turn;
  active: boolean;
  selectedClip: string | null;
  onClip: (clipId: string) => void;
  onShowEvidence?: () => void;
  /** Only for questions asked on this page. */
  onRetry?: () => void;
  review?: Review;
  evidenceRemoved?: boolean;
}) {
  const element = useRef<HTMLElement>(null);
  const { outcome } = turn;
  const live = !!onRetry;
  useEffect(() => {
    // The sample is read from the top; only a question just asked needs to come into view.
    if (live) element.current?.scrollIntoView({ block: "nearest" });
  }, [outcome, live]);
  const answer = outcome?.type === "answer" ? outcome.answer : null;
  const draft = turn.draft?.text ? turn.draft : null;
  return (
    <article ref={element} className="space-y-4 px-5 py-6 sm:px-6">
      <h3
        dir="auto"
        className="ml-auto w-fit max-w-[85%] rounded-xl bg-sage px-4 py-2.5 text-sm font-medium leading-6 text-sage-foreground [overflow-wrap:anywhere]"
      >
        {turn.question}
      </h3>
      <div className="space-y-4">
        <ToolCards tools={turn.tools ?? []} language={turn.language ?? "en"} />
        {/* The final answer replaces the streamed text; unfinished text stays marked. */}
        {draft && (!outcome || outcome.type === "stopped" || outcome.type === "error") && (
          <DraftText draft={draft} incomplete={!!outcome} />
        )}
        {!outcome && (
          <p aria-live="polite" className="flex items-center gap-2.5 text-sm text-muted-foreground">
            <span className="status-dot animate-pulse text-primary motion-reduce:animate-none" />
            {turn.step ? stepLabels[turn.step] : "Sending the question"}…
          </p>
        )}
      </div>
      <div aria-live="polite">
        {outcome?.type === "answer" && answer && (
          <>
            <AnswerText
              answer={answer}
              timeZone={(id) =>
                outcome.recordings[id]?.timezone ?? answer.plan.time_range?.timezone ?? "UTC"
              }
              selectedClip={selectedClip}
              onClip={onClip}
            />
            {evidenceRemoved && (
              <p className="max-w-[68ch] text-sm leading-7 text-muted-foreground">
                A recording behind this answer was deleted. The answer and the descriptions of its
                clips were removed with it.
              </p>
            )}
            {!evidenceRemoved && notes[answer.status] && (
              <p className="mt-2 max-w-[68ch] text-xs leading-5 text-muted-foreground">
                {notes[answer.status]}
              </p>
            )}
            {answer.confidence !== null && (
              <p className="mt-2 text-xs tabular-nums text-muted-foreground">
                Confidence {Math.round(answer.confidence * 100)}%
              </p>
            )}
            {review && (
              <VerdictButtons
                className="mt-4"
                label="Was this answer right?"
                target="answer"
                review={review}
              />
            )}
            {!active && allClips(answer).length > 0 && (
              <button type="button" className="subtle-link mt-3" onClick={onShowEvidence}>
                Show evidence for this answer
              </button>
            )}
          </>
        )}
        {outcome && outcome.type !== "answer" && <Unanswered outcome={outcome} onRetry={onRetry} />}
      </div>
    </article>
  );
}
