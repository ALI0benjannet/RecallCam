"use client";

import { useRef, useState, type FormEvent } from "react";
import { ArrowUp, Square } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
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
  onPurpose,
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
  onPurpose: (value: string) => void;
  onAsk: (question: string, purpose: string, limits: Limits) => void;
  onStop: () => void;
  onContextIssue: (field: string, message: string) => void;
}) {
  const form = useRef<HTMLFormElement>(null);
  const reason = useRef<HTMLInputElement>(null);
  const [purposeError, setPurposeError] = useState("");
  const invalidPurpose = !!purposeError && context.purpose.trim().length < 3;
  function submit(event: FormEvent) {
    event.preventDefault();
    if (disabled || busy || !question.trim()) return;
    try {
      const { purpose, limits } = questionContext(context, cameras);
      onAsk(question.trim(), purpose, limits);
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "Check your search context.");
      if (error instanceof ContextIssue) {
        if (error.field === "investigation-purpose") {
          setPurposeError(error.message);
          reason.current?.focus();
        } else onContextIssue(error.field, error.message);
      }
    }
  }
  return (
    <form
      ref={form}
      noValidate
      onSubmit={submit}
      className="shrink-0 bg-card px-4 pb-4 pt-3 sm:px-6 sm:pb-5"
    >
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
        <div className="mx-3 mb-3 grid items-center gap-x-3 gap-y-2 border-t pt-3 sm:grid-cols-[auto_minmax(0,1fr)]">
          <Label htmlFor="investigation-purpose" className="text-xs">
            Reason for this search{" "}
            <span className="font-normal text-muted-foreground">· required</span>
          </Label>
          <Input
            ref={reason}
            id="investigation-purpose"
            dir="auto"
            required
            minLength={3}
            maxLength={300}
            value={context.purpose}
            disabled={disabled || busy}
            placeholder="For example, a missing backpack reported at reception"
            className="h-10 text-base sm:h-9 sm:text-sm"
            aria-invalid={invalidPurpose}
            aria-describedby={
              invalidPurpose
                ? "investigation-purpose-help investigation-purpose-error"
                : "investigation-purpose-help"
            }
            onChange={(event) => {
              onPurpose(event.target.value);
              setPurposeError("");
            }}
          />
          <p id="investigation-purpose-help" className="sr-only">
            Saved with your question for review. Kept for your next message.
          </p>
          {invalidPurpose && (
            <p role="alert" id="investigation-purpose-error" className="field-error sm:col-span-2">
              {purposeError}
            </p>
          )}
        </div>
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
