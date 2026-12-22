"use client";

import { SlidersHorizontal } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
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
import { contextTimezone, type SearchContext } from "@/lib/investigation-context";
import type { Camera } from "@/lib/types";

export function SearchContextDialog({
  cameras,
  value,
  onChange,
  disabled,
  open,
  onOpenChange,
  issue,
}: {
  cameras: Camera[];
  value: SearchContext;
  onChange: (value: SearchContext) => void;
  disabled: boolean;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  issue: { field: string; message: string } | null;
}) {
  const zone = contextTimezone(cameras, value.camera);
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogTrigger asChild>
        <Button variant="outline" size="sm">
          <SlidersHorizontal className="size-3.5" aria-hidden />
          Search context
        </Button>
      </DialogTrigger>
      <DialogContent
        className="sm:max-w-xl"
        onOpenAutoFocus={(event) => {
          if (issue) {
            const field = document.getElementById(issue.field);
            if (field) {
              event.preventDefault();
              field.focus();
            }
          }
        }}
      >
        <DialogHeader>
          <DialogTitle>Search context</DialogTitle>
          <DialogDescription>
            Choose where and when to look. These settings apply to your next question.
          </DialogDescription>
        </DialogHeader>
        {issue && (
          <p role="alert" id="context-issue" className="field-error">
            {issue.message}
          </p>
        )}
        <div>
          <div className="form-field">
            <Label htmlFor="investigation-camera" className="text-xs">
              Camera
            </Label>
            <Select
              value={value.camera}
              disabled={disabled}
              onValueChange={(camera) => {
                const nextZone = contextTimezone(cameras, camera);
                onChange({
                  ...value,
                  camera,
                  ...(zone !== nextZone ? { from: "", until: "" } : {}),
                });
              }}
            >
              <SelectTrigger
                id="investigation-camera"
                className="w-full min-w-0"
                aria-invalid={issue?.field === "investigation-camera"}
                aria-describedby={
                  issue?.field === "investigation-camera" ? "context-issue" : undefined
                }
              >
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="all">All cameras</SelectItem>
                {cameras.map((c) => (
                  <SelectItem key={c.camera_id} value={c.camera_id}>
                    {c.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          <fieldset className="mt-5 grid min-w-0 gap-3 sm:grid-cols-2">
            <legend className="mb-2 text-xs font-medium">
              Period <span className="font-normal text-muted-foreground">· optional</span>
            </legend>
            {(
              [
                ["from", "From"],
                ["until", "Until"],
              ] as const
            ).map(([key, label]) => (
              <div className="form-field min-w-0" key={key}>
                <Label htmlFor={`investigation-${key}`} className="text-xs text-muted-foreground">
                  {label}
                </Label>
                <Input
                  id={`investigation-${key}`}
                  type="datetime-local"
                  className="min-w-0 max-w-full"
                  aria-invalid={issue?.field === `investigation-${key}`}
                  aria-describedby={
                    issue?.field === `investigation-${key}`
                      ? "investigation-period-help context-issue"
                      : "investigation-period-help"
                  }
                  disabled={disabled || !zone}
                  value={value[key]}
                  onChange={(event) => onChange({ ...value, [key]: event.target.value })}
                />
              </div>
            ))}
            <p id="investigation-period-help" className="field-help sm:col-span-2">
              {zone
                ? `Times are in ${zone}.`
                : cameras.length
                  ? "Choose one camera to set a period across different timezones."
                  : "Add a camera to select a period."}
            </p>
            {(value.from || value.until) && (
              <button
                type="button"
                disabled={disabled}
                onClick={() => onChange({ ...value, from: "", until: "" })}
                className="subtle-link text-xs disabled:opacity-50"
              >
                Clear period
              </button>
            )}
          </fieldset>
          <div className="form-field mt-5">
            <Label htmlFor="investigation-purpose" className="text-xs">
              Reason for this search <span className="text-muted-foreground">· required</span>
            </Label>
            <Textarea
              id="investigation-purpose"
              dir="auto"
              value={value.purpose}
              maxLength={300}
              disabled={disabled}
              placeholder="For example, a missing backpack reported at reception"
              className="min-h-24 resize-y text-base leading-6 sm:text-sm"
              aria-invalid={issue?.field === "investigation-purpose"}
              aria-describedby={
                issue?.field === "investigation-purpose"
                  ? "investigation-purpose-help context-issue"
                  : "investigation-purpose-help"
              }
              onChange={(event) => onChange({ ...value, purpose: event.target.value })}
            />
            <p id="investigation-purpose-help" className="field-help">
              Recorded with each question for review. Kept for your next message.
            </p>
          </div>
        </div>
        <DialogFooter>
          <DialogClose asChild>
            <Button>Done</Button>
          </DialogClose>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
