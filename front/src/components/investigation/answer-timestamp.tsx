"use client";

import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import type { TimestampTarget } from "@/lib/answer-timestamps";
import type { Recording } from "@/lib/investigation";

export function AnswerTimestamp({
  text,
  targets,
  recordings,
  onClip,
}: {
  text: string;
  targets: TimestampTarget[];
  recordings: Record<string, Recording>;
  onClip: (clipId: string, time?: number) => void;
}) {
  const label = (target: TimestampTarget) => {
    const recording = recordings[target.videoId];
    const source =
      recording.camera_name === recording.title
        ? recording.title
        : `${recording.camera_name} · ${recording.title}`;
    const when = new Intl.DateTimeFormat(undefined, {
      timeZone: recording.timezone,
      year: "numeric",
      month: "short",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
      hourCycle: "h23",
      timeZoneName: "shortOffset",
    }).format(new Date(target.instant));
    return `${source} · ${when}`;
  };
  const className =
    "rounded-sm font-semibold tabular-nums text-primary underline decoration-primary/40 underline-offset-4 hover:decoration-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2";
  if (targets.length === 1) {
    const target = targets[0];
    return (
      <button
        type="button"
        className={className}
        title={`Play ${label(target)}`}
        aria-label={`Play ${text} · ${label(target)}`}
        onClick={() => onClip(target.clipId, target.time)}
      >
        <bdi>{text}</bdi>
      </button>
    );
  }
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <button type="button" className={className} aria-label={`Choose a source for ${text}`}>
          <bdi>{text}</bdi>
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent className="max-h-72 max-w-[min(32rem,calc(100vw-2rem))]">
        <DropdownMenuLabel>Play {text} from…</DropdownMenuLabel>
        {targets.map((target) => (
          <DropdownMenuItem
            key={`${target.videoId}:${target.instant}`}
            onSelect={() => onClip(target.clipId, target.time)}
          >
            <span className="whitespace-normal break-words">{label(target)}</span>
          </DropdownMenuItem>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
