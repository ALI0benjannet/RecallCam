"use client";

import { ChevronDown, SlidersHorizontal } from "lucide-react";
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

export function SearchContextPanel({
  cameras,
  value,
  onChange,
  disabled,
  expanded,
  onExpand,
}: {
  cameras: Camera[];
  value: SearchContext;
  onChange: (value: SearchContext) => void;
  disabled: boolean;
  expanded: boolean;
  onExpand: (expanded: boolean) => void;
}) {
  const zone = contextTimezone(cameras, value.camera);
  const cameraName =
    value.camera === "all"
      ? "All cameras"
      : (cameras.find((c) => c.camera_id === value.camera)?.name ?? "Choose a camera");
  return (
    <section className="panel min-w-0" aria-labelledby="search-context-title">
      <button
        type="button"
        onClick={() => onExpand(!expanded)}
        aria-expanded={expanded}
        aria-controls="search-context-fields"
        className="flex w-full items-start gap-3 rounded-xl px-5 py-4 text-left transition-colors hover:bg-muted/50"
      >
        <SlidersHorizontal className="mt-0.5 size-4 shrink-0 text-primary" aria-hidden />
        <span className="min-w-0 flex-1">
          <span id="search-context-title" className="block text-[13px] font-semibold">
            Search context
          </span>
          <span className="mt-1 block truncate text-xs text-muted-foreground">
            {cameraName} · {value.from && value.until ? "Selected period" : "Any time"}
          </span>
          {!expanded && (
            <span className="mt-1 block truncate text-xs text-muted-foreground">
              {value.purpose.trim() || "Add a search reason before sending"}
            </span>
          )}
        </span>
        <ChevronDown
          className={`mt-0.5 size-4 shrink-0 text-muted-foreground transition-transform motion-reduce:transition-none ${expanded ? "rotate-180" : ""}`}
          aria-hidden
        />
      </button>
      <div id="search-context-fields" hidden={!expanded} className="border-t px-5 py-5">
        <div className="form-field">
          <Label htmlFor="investigation-camera" className="text-xs">
            Camera
          </Label>
          <Select
            value={value.camera}
            disabled={disabled}
            onValueChange={(camera) => {
              const nextZone = contextTimezone(cameras, camera);
              onChange({ ...value, camera, ...(zone !== nextZone ? { from: "", until: "" } : {}) });
            }}
          >
            <SelectTrigger id="investigation-camera" className="w-full min-w-0">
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
        <fieldset className="mt-5 min-w-0 space-y-3">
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
                className="min-w-0 max-w-full text-xs"
                aria-describedby="investigation-period-help"
                disabled={disabled || !zone}
                value={value[key]}
                onChange={(event) => onChange({ ...value, [key]: event.target.value })}
              />
            </div>
          ))}
          <p id="investigation-period-help" className="field-help">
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
            className="min-h-20 resize-y text-xs leading-5"
            aria-describedby="investigation-purpose-help"
            onChange={(event) => onChange({ ...value, purpose: event.target.value })}
          />
          <p id="investigation-purpose-help" className="field-help">
            Recorded with each question for review. Kept for your next message.
          </p>
        </div>
      </div>
    </section>
  );
}
