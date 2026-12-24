"use client";

import Link from "next/link";
import {
  Activity,
  ArrowUpRight,
  Check,
  ChevronDown,
  LoaderCircle,
  Minus,
  RotateCcw,
  X,
} from "lucide-react";
import { useAuth } from "@/components/auth-provider";
import { cn } from "@/lib/utils";
import { stepLabels, toolText, type ToolCard, type Turn } from "@/lib/investigation";

const toolNames = {
  search: "search_chunks",
  events: "query_events",
  tracks: "search_tracks",
  summary: "get_summary",
  moment: "ground_moment",
  inspect: "inspect_clip",
  other: "tool",
};

function ToolEvent({ card, turn }: { card: ToolCard; turn: Turn }) {
  const text = toolText[turn.language ?? "en"];
  const stillRunning =
    card.state === "running" &&
    !turn.outcome &&
    turn.tools?.find((item) => item.call_id === card.call_id)?.state === "running";
  const Icon =
    card.state === "running"
      ? stillRunning
        ? LoaderCircle
        : Activity
      : card.state === "completed"
        ? Check
        : card.state === "cancelled"
          ? Minus
          : X;
  return (
    <>
      <Icon
        aria-hidden
        className={cn(
          "mt-0.5 size-3.5 shrink-0",
          stillRunning && "animate-spin text-primary motion-reduce:animate-none",
          card.state === "failed" && "text-destructive",
        )}
      />
      <div className="min-w-0" lang={turn.language ?? "en"} dir="auto">
        <p className="text-xs leading-5">
          {text.labels[card.tool]}{" "}
          <span className="text-muted-foreground">
            ·{" "}
            {card.state === "running"
              ? { en: "started", fr: "démarré", ar: "بدأ" }[turn.language ?? "en"]
              : text.states[card.state]}
            {card.state === "completed" && card.found !== null
              ? ` · ${text.found(card.found)}`
              : ""}
          </span>
        </p>
        <p className="break-words text-[10px] leading-5 text-muted-foreground">
          {toolNames[card.tool]}
        </p>
      </div>
    </>
  );
}

export function ResponseActivity({ turn }: { turn: Turn }) {
  const { user } = useAuth();
  const tools = turn.tools ?? [];
  const entries = turn.activity?.length
    ? turn.activity
    : tools.map((card) => ({ id: card.call_id, kind: "tool" as const, card }));
  if (!entries.length && !turn.step) return null;
  const pending = !turn.outcome;
  const answer = turn.outcome?.type === "answer" ? turn.outcome.answer : null;
  return (
    <details className="group/activity min-w-0 rounded-lg border bg-muted/25 text-muted-foreground">
      <summary className="flex min-h-11 cursor-pointer list-none items-center gap-2.5 rounded-lg px-3 text-xs hover:bg-muted/50 [&::-webkit-details-marker]:hidden">
        {pending ? (
          <LoaderCircle
            className="size-3.5 shrink-0 animate-spin text-primary motion-reduce:animate-none"
            aria-hidden
          />
        ) : (
          <Activity className="size-3.5 shrink-0" aria-hidden />
        )}
        <span className="font-medium text-foreground">Activity</span>
        <span className="min-w-0 flex-1 truncate">
          {pending && turn.step
            ? stepLabels[turn.step]
            : tools.length
              ? `${tools.length} tool ${tools.length === 1 ? "call" : "calls"}`
              : "Request steps"}
        </span>
        <ChevronDown
          className="size-3.5 shrink-0 transition-transform group-open/activity:rotate-180 motion-reduce:transition-none"
          aria-hidden
        />
      </summary>
      <div className="border-t px-3 py-3">
        <p className="mb-3 text-[11px] leading-5">Public request steps and tool activity.</p>
        <ol className="space-y-3" aria-label="Response activity">
          {entries.map((entry) => (
            <li key={entry.id} className="flex items-start gap-2.5">
              {entry.kind === "tool" ? (
                <ToolEvent card={entry.card} turn={turn} />
              ) : entry.kind === "reset" ? (
                <>
                  <RotateCcw className="mt-0.5 size-3.5 shrink-0" aria-hidden />
                  <span className="text-xs leading-5">Previous draft withdrawn</span>
                </>
              ) : (
                <>
                  <Check className="mt-0.5 size-3.5 shrink-0 text-primary" aria-hidden />
                  <span className="text-xs leading-5">{stepLabels[entry.step]}</span>
                </>
              )}
            </li>
          ))}
          {turn.outcome && (
            <li className="flex items-start gap-2.5 border-t pt-3">
              <Minus className="mt-0.5 size-3.5 shrink-0" aria-hidden />
              <span className="text-xs leading-5">
                {turn.outcome.type === "stopped"
                  ? "Response stopped"
                  : turn.outcome.type === "error" || answer?.status === "FAILED"
                    ? "Request ended with an error"
                    : turn.outcome.type === "rejection"
                      ? "Request declined"
                      : "Response finished"}
              </span>
            </li>
          )}
        </ol>
        {answer && user?.permissions.includes("audit:read") && (
          <Link
            href={`/history/${answer.query_id}`}
            className="mt-4 inline-flex min-h-9 items-center gap-1.5 text-xs font-medium text-primary hover:underline"
          >
            Open stored audit details
            <ArrowUpRight className="size-3.5" aria-hidden />
          </Link>
        )}
      </div>
    </details>
  );
}
