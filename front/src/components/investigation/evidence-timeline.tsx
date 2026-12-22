"use client";

import { useState } from "react";
import { Play } from "lucide-react";
import { cn } from "cn";
import {
  allClips,
  citationNumbers,
  formatClock,
  formatDay,
  type Answer,
  type EvidenceClip,
  type Recording,
} from "@/lib/investigation";

const MARKER = 0.07; // smallest marker width, as a share of the track, so it stays clickable

type Placed = { clip: EvidenceClip; left: number; width: number; lane: number };

/** Clips too close to show side by side go on separate lanes. */
function place(clips: EvidenceClip[], start: number, span: number): Placed[] {
  const ends: number[] = [];
  return [...clips]
    .sort((a, b) => Date.parse(a.t_start_abs) - Date.parse(b.t_start_abs))
    .map((clip) => {
      const from = Date.parse(clip.t_start_abs);
      const left = Math.max(0, Math.min((from - start) / span, 1 - MARKER));
      const width = Math.min(
        1 - left,
        Math.max(MARKER, (Date.parse(clip.t_end_abs) - from) / span),
      );
      const free = ends.findIndex((end) => end <= left + 1e-6);
      const lane = free === -1 ? ends.length : free;
      ends[lane] = left + width;
      return { clip, left, width, lane };
    });
}

/** Expects at least one clip. */
export function EvidenceTimeline({
  answer,
  recordings,
  selectedClip,
  onClip,
  isDeleted,
}: {
  answer: Answer;
  recordings: Record<string, Recording>;
  selectedClip: string | null;
  onClip: (clipId: string) => void;
  isDeleted: (videoId: string) => boolean;
}) {
  const [whole, setWhole] = useState(false);
  const clips = allClips(answer);
  const numbers = citationNumbers(answer);
  const period = answer.plan.time_range;
  const timeZone = recordings[clips[0].video_id]?.timezone ?? period?.timezone ?? "UTC";

  const first = Math.min(...clips.map((clip) => Date.parse(clip.t_start_abs)));
  const last = Math.max(...clips.map((clip) => Date.parse(clip.t_end_abs)));
  const margin = Math.max((last - first) * 0.1, 5000);
  const close = [first - margin, last + margin];
  const full = period ? [Date.parse(period.t_start_abs), Date.parse(period.t_end_abs)] : close;
  // In a long period, clips a few seconds apart would all sit on the same spot.
  const canZoom = close[1] - close[0] < (full[1] - full[0]) / 4;
  const [start, end] = canZoom && !whole ? close : full;
  const span = Math.max(end - start, 1000);

  const cameras = [...new Set(clips.map((clip) => clip.clip.camera_id))];
  const iso = (time: number) => new Date(time).toISOString();
  const days = [formatDay(iso(start), timeZone), formatDay(iso(end), timeZone)];
  return (
    <section aria-labelledby="timeline-title" className="border-t px-5 py-5">
      <div className="flex min-h-6 items-center justify-between gap-3">
        <h3 id="timeline-title" className="text-xs font-semibold">
          Timeline
        </h3>
        {canZoom && (
          <button type="button" className="subtle-link" onClick={() => setWhole((on) => !on)}>
            {whole ? "Zoom to clips" : "Show whole period"}
          </button>
        )}
      </div>
      <div className="mt-3 space-y-3">
        {cameras.map((camera) => {
          const placed = place(
            clips.filter((clip) => clip.clip.camera_id === camera),
            start,
            span,
          );
          const lanes = Math.max(...placed.map((item) => item.lane)) + 1;
          const name =
            recordings[placed[0].clip.video_id]?.camera_name ??
            (isDeleted(placed[0].clip.video_id) ? "Deleted recording" : "Unnamed camera");
          return (
            <div key={camera}>
              <p className="mb-1.5 truncate text-xs text-muted-foreground">{name}</p>
              <div
                className="relative rounded-md bg-muted"
                style={{ height: `${lanes * 28 + 4}px` }}
              >
                {placed.map(({ clip, left, width, lane }) => {
                  const number = numbers.get(clip.id);
                  const from = formatClock(clip.t_start_abs, timeZone);
                  return (
                    <button
                      key={clip.id}
                      type="button"
                      aria-label={`Play ${number ? `evidence ${number}` : "uncited clip"}, ${name}, from ${from}`}
                      title={`${name} · ${formatDay(clip.t_start_abs, timeZone)} · ${from}–${formatClock(clip.t_end_abs, timeZone)} · ${timeZone}`}
                      aria-pressed={selectedClip === clip.id}
                      disabled={isDeleted(clip.video_id)}
                      onClick={() => onClip(clip.id)}
                      className={cn(
                        "absolute grid h-6 place-items-center rounded border text-[11px] font-semibold tabular-nums transition-[background-color,border-color,color,transform] duration-150 active:scale-[0.97] disabled:pointer-events-none disabled:opacity-60",
                        selectedClip === clip.id
                          ? "border-primary bg-primary text-primary-foreground"
                          : number
                            ? "border-sage-foreground/30 bg-highlight text-sage-foreground hover:border-primary"
                            : "border-dashed border-muted-foreground/60 bg-card text-muted-foreground hover:border-primary",
                      )}
                      style={{
                        left: `${left * 100}%`,
                        top: `${lane * 28 + 4}px`,
                        width: `${width * 100}%`,
                      }}
                    >
                      {number ?? <Play className="size-3" aria-hidden />}
                    </button>
                  );
                })}
              </div>
            </div>
          );
        })}
      </div>
      <div className="mt-2 flex justify-between text-[11px] tabular-nums text-muted-foreground">
        {[start, start + span / 2, end].map((time) => (
          <span key={time}>{formatClock(iso(time), timeZone, span < 600_000)}</span>
        ))}
      </div>
      <p className="mt-1 text-[11px] text-muted-foreground">
        {days[0] === days[1] ? days[0] : `${days[0]} to ${days[1]}`}, {timeZone} time
      </p>
    </section>
  );
}
