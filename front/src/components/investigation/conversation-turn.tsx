"use client";

import { Bot } from "lucide-react";
import { AnswerTimestamp } from "@/components/investigation/answer-timestamp";
import { answerParts } from "@/lib/answer-timestamps";
import { ResponseActivity } from "@/components/investigation/response-activity";
import { cn } from "cn";
import { VerdictButtons, type Review } from "@/components/investigation/review";
import { Button } from "@/components/ui/button";
import {
  allClips,
  citationNumbers,
  formatClock,
  stepLabels,
  type Answer,
  type Draft,
  type Outcome,
  type Recording,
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
  recordings,
}: {
  answer: Answer;
  recordings: Record<string, Recording>;
  timeZone: (videoId: string) => string;
  selectedClip: string | null;
  onClip: (clipId: string, time?: number) => void;
}) {
  const numbers = citationNumbers(answer);
  return (
    <div lang={answer.plan.language} className="max-w-[75ch] space-y-3 text-sm leading-7">
      {answer.text
        .split(/\n+/)
        .filter((line) => line.trim())
        .map((line, index) => (
          <p key={index} dir="auto">
            {answerParts(line, answer.citations, (id) => recordings[id]?.timezone ?? "").map(
              (part, position) => {
                if (part.kind === "text") return part.text;
                if (part.kind === "timestamp")
                  return (
                    <AnswerTimestamp
                      key={position}
                      text={part.text}
                      targets={part.targets}
                      recordings={recordings}
                      onClip={onClip}
                    />
                  );
                const clip = part.clip;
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
              },
            )}
          </p>
        ))}
    </div>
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
        "max-w-[75ch] space-y-3 text-sm leading-7",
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
          "max-w-[75ch] text-sm leading-7",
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
  onClip: (clipId: string, time?: number) => void;
  onShowEvidence?: () => void;
  /** Only for questions asked on this page. */
  onRetry?: () => void;
  review?: Review;
  evidenceRemoved?: boolean;
}) {
  const { outcome } = turn;
  const answer = outcome?.type === "answer" ? outcome.answer : null;
  const draft = turn.draft?.text ? turn.draft : null;
  return (
    <article className="mx-auto w-full max-w-[90ch] space-y-5 px-5 py-6 sm:px-7 sm:py-7">
      <h3
        dir="auto"
        className="ml-auto w-fit max-w-[85%] rounded-2xl bg-sage px-4 py-2.5 text-sm font-medium leading-6 text-sage-foreground [overflow-wrap:anywhere]"
      >
        {turn.question}
      </h3>
      <div className="flex items-center gap-2 text-xs font-semibold text-foreground">
        <span className="grid size-7 place-items-center rounded-lg bg-sage text-primary">
          <Bot className="size-4" aria-hidden />
        </span>
        RecallCam
      </div>
      <div className="space-y-4">
        <ResponseActivity turn={turn} />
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
              recordings={outcome.recordings}
              timeZone={(id) =>
                outcome.recordings[id]?.timezone ?? answer.plan.time_range?.timezone ?? "UTC"
              }
              selectedClip={selectedClip}
              onClip={onClip}
            />
            {evidenceRemoved && (
              <p className="max-w-[75ch] text-sm leading-7 text-muted-foreground">
                A recording behind this answer was deleted. The answer and the descriptions of its
                clips were removed with it.
              </p>
            )}
            {!evidenceRemoved &&
              (answer.status !== "NOT_FOUND" || allClips(answer).length > 0) &&
              notes[answer.status] && (
                <p className="mt-2 max-w-[75ch] text-xs leading-5 text-muted-foreground">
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
