"use client";

import { useRef, type FormEvent } from "react";
import { ArrowUp, Square } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { ContextIssue, questionContext, type SearchContext } from "@/lib/investigation-context";
import type { Limits } from "@/lib/investigation";
import type { Camera } from "@/lib/types";

export function QuestionForm({
  cameras,
  context,
  disabled,
  busy,
  question,
  onQuestion,
  onAsk,
  onStop,
  onContextIssue,
}: {
  cameras: Camera[];
  context: SearchContext;
  disabled: boolean;
  busy: boolean;
  question: string;
  onQuestion: (value: string) => void;
  onAsk: (question: string, purpose: string, limits: Limits) => void;
  onStop: () => void;
  onContextIssue: (field: string, message: string) => void;
}) {
  const form = useRef<HTMLFormElement>(null);
  function submit(event: FormEvent) {
    event.preventDefault();
    if (disabled || busy || !question.trim()) return;
    try {
      const { purpose, limits } = questionContext(context, cameras);
      onAsk(question.trim(), purpose, limits);
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "Check your search context.");
      if (error instanceof ContextIssue) onContextIssue(error.field, error.message);
    }
  }
  return (
    <form ref={form} onSubmit={submit} className="shrink-0 bg-card px-4 pb-4 pt-3 sm:px-6 sm:pb-5">
      <div className="rounded-2xl border bg-background/60 p-2 transition-colors focus-within:border-primary">
        <Textarea
          aria-label="Your question"
          dir="auto"
          disabled={disabled}
          maxLength={1000}
          value={question}
          placeholder="Ask about your recordings…"
          rows={2}
          className="max-h-40 min-h-16 resize-y border-0 bg-transparent px-3 py-2 text-sm leading-6 shadow-none focus-visible:ring-0"
          onChange={(event) => onQuestion(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
              event.preventDefault();
              form.current?.requestSubmit();
            }
          }}
        />
        <div className="flex items-center justify-between gap-3 px-2 pb-1">
          <p className="text-[11px] leading-5 text-muted-foreground">
            Enter to send <span aria-hidden>·</span> Shift + Enter for a new line
          </p>
          {busy ? (
            <Button
              type="button"
              size="icon-lg"
              variant="outline"
              aria-label="Stop response"
              title="Stop response"
              className="shrink-0 rounded-full"
              onClick={onStop}
            >
              <Square className="size-3.5 fill-current" aria-hidden />
            </Button>
          ) : (
            <Button
              type="submit"
              size="icon-lg"
              aria-label="Send message"
              title="Send message"
              className="shrink-0 rounded-full"
              disabled={disabled || !question.trim()}
            >
              <ArrowUp className="size-5" aria-hidden />
            </Button>
          )}
        </div>
      </div>
      <p className="mt-2.5 text-center text-[10px] leading-4 text-muted-foreground">
        Each message is answered independently. Check the cited evidence.
      </p>
    </form>
  );
}
