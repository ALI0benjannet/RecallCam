"use client";

import { useRef, useState } from "react";
import { cn } from "cn";
import { notifyError } from "@/components/feedback";
import { sendVerdict, type Verdict, type Verdicts } from "@/lib/investigation";

export type Review = {
  queryId: string;
  verdicts: Verdicts;
  give: (target: string, verdict: Verdict | null) => void;
};

const options: { value: Verdict; label: string }[] = [
  { value: "correct", label: "Correct" },
  { value: "wrong", label: "Wrong" },
];

/** Verdicts of the questions on this page. They show at once and are undone if saving fails. */
export function useReviews(initial: Record<string, Verdicts> = {}) {
  const [all, setAll] = useState(initial);
  const pending = useRef(new Set<string>());
  function set(queryId: string, target: string, verdict: Verdict | null) {
    setAll((previous) => {
      const verdicts = { ...previous[queryId] };
      if (verdict) verdicts[target] = verdict;
      else delete verdicts[target];
      return { ...previous, [queryId]: verdicts };
    });
  }
  return (queryId: string): Review => ({
    queryId,
    verdicts: all[queryId] ?? {},
    give(target, verdict) {
      const key = `${queryId}:${target}`;
      if (pending.current.has(key)) return; // two requests could arrive in the wrong order
      pending.current.add(key);
      const before = all[queryId]?.[target] ?? null;
      set(queryId, target, verdict);
      sendVerdict(queryId, target, verdict)
        .catch((error: unknown) => {
          set(queryId, target, before);
          notifyError(error);
        })
        .finally(() => pending.current.delete(key));
    },
  });
}

export function VerdictButtons({
  label,
  target,
  review,
  className,
}: {
  label: string;
  target: string;
  review: Review;
  className?: string;
}) {
  const current = review.verdicts[target];
  return (
    <div
      role="group"
      aria-label={label}
      className={cn("flex flex-wrap items-center gap-x-3 gap-y-2", className)}
    >
      <span className="text-xs text-muted-foreground">{label}</span>
      <span className="flex gap-1.5">
        {options.map(({ value, label: text }) => (
          <button
            key={value}
            type="button"
            aria-pressed={current === value}
            onClick={() => review.give(target, current === value ? null : value)}
            className={cn(
              "min-h-7 rounded-md border px-2.5 text-xs font-medium transition-[background-color,border-color,color,transform] duration-150 active:scale-[0.97]",
              current === value
                ? "border-primary bg-primary text-primary-foreground"
                : "bg-card hover:border-primary",
            )}
          >
            {text}
          </button>
        ))}
      </span>
    </div>
  );
}
