"use client";

import { useRef, useState, type FormEvent } from "react";
import { ArrowUp, Square } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import type { Limits } from "@/lib/investigation";
import { cameraTimeOffsets } from "@/lib/media";
import type { Camera } from "@/lib/types";

/** The widest reading of a repeated hour (clock change) is kept, so no footage is left out. */
function toInstant(local: string, timeZone: string, edge: "start" | "end") {
  const instants = cameraTimeOffsets(local, timeZone)
    .map((offset) => `${local}:00${offset}`)
    .sort((a, b) => Date.parse(a) - Date.parse(b));
  return (edge === "start" ? instants[0] : instants.at(-1)) ?? null;
}

export function QuestionForm({
  cameras,
  disabled,
  busy,
  question,
  onQuestion,
  onAsk,
  onStop,
}: {
  cameras: Camera[];
  disabled: boolean;
  busy: boolean;
  question: string;
  onQuestion: (value: string) => void;
  onAsk: (question: string, purpose: string, limits: Limits) => void;
  onStop: () => void;
}) {
  const form = useRef<HTMLFormElement>(null);
  const [camera, setCamera] = useState("all");
  const [purpose, setPurpose] = useState("");
  const [from, setFrom] = useState("");
  const [until, setUntil] = useState("");
  const zones = new Set(
    cameras.filter((c) => camera === "all" || c.camera_id === camera).map((c) => c.timezone),
  );
  const timeZone = zones.size === 1 ? [...zones][0] : null;

  function submit(event: FormEvent) {
    event.preventDefault();
    if (disabled || busy || !question.trim()) return;
    if (purpose.trim().length < 3) {
      toast.error("Give the reason for this search first.");
      document.getElementById("investigation-purpose")?.focus();
      return;
    }
    const limits: Limits = {
      camera_ids: camera === "all" ? [] : [camera],
      t_start_abs: null,
      t_end_abs: null,
    };
    if (timeZone && (from || until)) {
      if (!from || !until) {
        toast.error("Give both the start and the end of the period.");
        return;
      }
      limits.t_start_abs = toInstant(from, timeZone, "start");
      limits.t_end_abs = toInstant(until, timeZone, "end");
      if (!limits.t_start_abs || !limits.t_end_abs) {
        toast.error("This time does not exist in the camera’s timezone. Choose another one.");
        return;
      }
      if (Date.parse(limits.t_start_abs) >= Date.parse(limits.t_end_abs)) {
        toast.error("The period end must be later than its start.");
        return;
      }
    }
    onAsk(question.trim(), purpose.trim(), limits);
  }

  return (
    <form ref={form} onSubmit={submit} className="shrink-0 border-t p-4 sm:p-5">
      <div className="grid gap-3 sm:grid-cols-3">
        <div className="form-field min-w-0 content-start">
          <Label htmlFor="investigation-camera" className="text-xs">
            Camera
          </Label>
          <Select value={camera} onValueChange={setCamera} disabled={disabled}>
            <SelectTrigger id="investigation-camera" className="w-full">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="all">All cameras</SelectItem>
              {cameras.map((item) => (
                <SelectItem key={item.camera_id} value={item.camera_id}>
                  {item.name}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
        {(
          [
            ["from", "From", from, setFrom],
            ["until", "Until", until, setUntil],
          ] as const
        ).map(([id, label, value, change]) => (
          <div key={id} className="form-field min-w-0 content-start">
            <Label htmlFor={`investigation-${id}`} className="text-xs">
              {label}
            </Label>
            <Input
              id={`investigation-${id}`}
              type="datetime-local"
              aria-describedby="investigation-period-help"
              disabled={disabled || !timeZone}
              value={value}
              onChange={(event) => change(event.target.value)}
            />
          </div>
        ))}
      </div>
      <p id="investigation-period-help" className="field-help mt-2">
        {timeZone
          ? `Optional period, in ${timeZone} time.`
          : cameras.length
            ? "These cameras use different timezones. Choose one camera to set a period."
            : "A period can be set once a camera is available."}
      </p>
      <div className="form-field mt-3">
        <Label htmlFor="investigation-purpose" className="text-xs">
          Reason for this search
        </Label>
        <Input
          id="investigation-purpose"
          dir="auto"
          disabled={disabled}
          maxLength={300}
          value={purpose}
          placeholder="Lost backpack reported at reception"
          aria-describedby="investigation-purpose-help"
          onChange={(event) => setPurpose(event.target.value)}
        />
        <p id="investigation-purpose-help" className="field-help">
          Required. Supervisors can review each question, its reason and the clips it returned.
        </p>
      </div>
      <div className="mt-3 rounded-lg border bg-card transition-colors duration-150 focus-within:border-primary">
        <Textarea
          aria-label="Your question"
          dir="auto"
          disabled={disabled}
          maxLength={1000}
          value={question}
          placeholder="When did a person with a red backpack enter?"
          className="max-h-40 min-h-16 resize-none border-0 p-3.5 shadow-none focus-visible:ring-0"
          onChange={(event) => onQuestion(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
              event.preventDefault();
              form.current?.requestSubmit();
            }
          }}
        />
        <div className="flex items-center justify-between gap-3 px-3.5 pb-3">
          <p className="field-help">
            Each question is answered on its own, in English, French or Arabic.
          </p>
          {busy ? (
            <Button
              key="stop"
              type="button"
              size="sm"
              variant="outline"
              className="active:scale-[0.97]"
              onClick={onStop}
            >
              <Square className="size-3" />
              Stop
            </Button>
          ) : (
            <Button
              key="ask"
              size="sm"
              className="active:scale-[0.97]"
              disabled={disabled || !question.trim()}
            >
              <ArrowUp className="size-3.5" />
              Ask
            </Button>
          )}
        </div>
      </div>
    </form>
  );
}
