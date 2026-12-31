"use client";

import { useRef, useState, type FormEvent } from "react";
import { ArrowUp, Check, LoaderCircle, Mic, Square } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { ContextIssue, questionContext, type SearchContext } from "@/lib/investigation-context";
import type { Limits } from "@/lib/investigation";
import { SPEECH_LANGUAGES } from "@/lib/speech/models.ts";
import type { SpeechLanguage } from "@/lib/speech/protocol.ts";
import { appendDictation } from "@/lib/speech/transcript.ts";
import { useSpeechToText } from "@/lib/speech/use-speech.ts";
import type { Camera } from "@/lib/types";

const speechWaveHeights = ["h-2", "h-3.5", "h-5", "h-3", "h-4", "h-5", "h-3", "h-2.5", "h-1.5"];

function SpeechWave() {
  return (
    <span className="flex h-5 items-center gap-[3px]" aria-hidden="true">
      {speechWaveHeights.map((height, index) => (
        <span
          key={`${height}-${index}`}
          className={`w-1 origin-center rounded-full bg-primary motion-safe:animate-[speech-wave_1.25s_ease-in-out_infinite] ${height}`}
          style={{ animationDelay: `${-0.2 - index * 0.11}s` }}
        />
      ))}
    </span>
  );
}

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
  const questionRef = useRef(question);
  questionRef.current = question;
  const [purposeError, setPurposeError] = useState("");
  const [dictationLanguage, setDictationLanguage] = useState<SpeechLanguage>("en");
  const selectedLanguage =
    SPEECH_LANGUAGES.find((item) => item.id === dictationLanguage) ?? SPEECH_LANGUAGES[0];
  const speech = useSpeechToText({
    disabled: disabled || busy,
    language: dictationLanguage,
    onTranscript: (text) => {
      const next = appendDictation(questionRef.current, text, 1000);
      if (next === questionRef.current) return;
      questionRef.current = next;
      onQuestion(next);
    },
  });
  const invalidPurpose = !!purposeError && context.purpose.trim().length < 3;
  const listening = speech.phase === "recording" && !speech.message;
  const speechStatus =
    speech.phase === "requesting"
      ? "Waiting for microphone permission…"
      : speech.phase === "loading"
        ? "Preparing on-device speech model…"
        : speech.phase === "downloading"
          ? speech.progress === null
            ? "Downloading speech model…"
            : `Downloading speech model ${speech.progress}%…`
          : speech.phase === "recording"
            ? (speech.message ?? "")
            : speech.phase === "transcribing"
              ? "Transcribing final words…"
              : speech.phase === "error"
                ? (speech.message ?? "Speech input is unavailable.")
                : "";
  const speechActive = speech.busy;
  const speechLabel =
    speech.phase === "recording"
      ? "Stop dictation"
      : speech.phase === "transcribing"
        ? "Transcribing speech"
        : speechActive
          ? "Cancel speech input"
          : "Dictate a question";
  function submit(event: FormEvent) {
    event.preventDefault();
    if (disabled || busy || speechActive || !question.trim()) return;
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
          onChange={(event) => {
            questionRef.current = event.target.value;
            onQuestion(event.target.value);
          }}
          onKeyDown={(event) => {
            if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
              event.preventDefault();
              form.current?.requestSubmit();
            }
          }}
        />
        {speech.preview && (
          <p
            dir="auto"
            aria-label="Live transcript"
            className="mx-3 mb-2 break-words rounded-lg bg-sage/70 px-3 py-2 text-sm leading-6 text-sage-foreground"
          >
            {speech.preview}
          </p>
        )}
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
        <div className="relative flex items-center justify-between gap-3 px-2 pb-1">
          <div className="min-w-0 flex-1">
            {speech.phase === "idle" ? (
              <p className="text-[11px] leading-5 text-muted-foreground">
                Enter to send <span aria-hidden>·</span> Shift + Enter for a new line
              </p>
            ) : !listening ? (
              <p
                role={speech.phase === "error" ? "alert" : "status"}
                className={`flex min-w-0 items-start gap-1.5 text-[11px] leading-5 ${
                  speech.phase === "error" ? "text-destructive" : "text-muted-foreground"
                }`}
              >
                {speech.phase !== "error" ? (
                  <LoaderCircle
                    className="mt-1 size-3 shrink-0 animate-spin motion-reduce:animate-none"
                    aria-hidden
                  />
                ) : null}
                <span className="min-w-0 break-words">{speechStatus}</span>
              </p>
            ) : null}
          </div>
          <div className="flex shrink-0 items-center gap-2">
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button
                  type="button"
                  size="icon-lg"
                  variant="outline"
                  aria-label={`Dictation language: ${selectedLanguage.label}`}
                  title={`Dictation language: ${selectedLanguage.label}`}
                  className={`shrink-0 rounded-full text-[11px] font-semibold tracking-wide ${
                    listening ? "invisible" : ""
                  }`}
                  disabled={disabled || busy || speech.busy}
                >
                  {selectedLanguage.short}
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent side="top" align="end" className="w-44">
                <DropdownMenuLabel className="py-1.5">Dictation language</DropdownMenuLabel>
                {SPEECH_LANGUAGES.map((item) => (
                  <DropdownMenuItem
                    key={item.id}
                    onSelect={() => setDictationLanguage(item.id)}
                    aria-current={item.id === dictationLanguage ? "true" : undefined}
                  >
                    <Check
                      className={`size-4 ${
                        item.id === dictationLanguage ? "text-primary" : "opacity-0"
                      }`}
                      aria-hidden
                    />
                    <span dir="auto">{item.label}</span>
                    <span className="ml-auto text-[11px] text-muted-foreground">{item.short}</span>
                  </DropdownMenuItem>
                ))}
              </DropdownMenuContent>
            </DropdownMenu>
            <Button
              type="button"
              size="icon-lg"
              variant={speech.phase === "recording" ? "default" : "outline"}
              aria-label={speechLabel}
              title={
                speech.phase === "idle" || speech.phase === "error"
                  ? "Dictate a question in English, French or Arabic. Audio stays in your browser."
                  : speechLabel
              }
              className="shrink-0 rounded-full"
              disabled={disabled || busy || speech.phase === "transcribing"}
              onClick={speech.toggle}
            >
              {speech.phase === "recording" ? (
                <Square className="size-3.5 fill-current" aria-hidden />
              ) : speech.phase === "requesting" ||
                speech.phase === "loading" ||
                speech.phase === "downloading" ||
                speech.phase === "transcribing" ? (
                <LoaderCircle
                  className="size-4 animate-spin motion-reduce:animate-none"
                  aria-hidden
                />
              ) : (
                <Mic className="size-4" aria-hidden />
              )}
            </Button>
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
                disabled={disabled || speechActive || !question.trim()}
              >
                <ArrowUp className="size-5" aria-hidden />
              </Button>
            )}
          </div>
          {listening && (
            <div className="pointer-events-none absolute inset-0 flex items-center justify-center">
              <div role="status">
                <SpeechWave />
                <span className="sr-only">
                  {speech.transcribing ? "Listening and transcribing on device" : "Listening"}
                </span>
              </div>
            </div>
          )}
        </div>
      </div>
      <p className="mt-2.5 text-center text-[10px] leading-4 text-muted-foreground">
        Each message is answered independently. Check the cited evidence.
      </p>
    </form>
  );
}
