"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { cn } from "cn";
import { ArrowUpRight, Download, Film, Play } from "lucide-react";
import { toast } from "sonner";
import { useAuth } from "@/components/auth-provider";
import { notifyError } from "@/components/feedback";
import { EvidenceTimeline } from "@/components/investigation/evidence-timeline";
import { VerdictButtons, type Review } from "@/components/investigation/review";
import {
  RecordingPlayer,
  type RecordingPlaybackState,
  type RecordingPlayerHandle,
} from "@/components/recording-player";
import { Button } from "@/components/ui/button";
import { api, errorMessage } from "@/lib/api-client";
import {
  allClips,
  citationNumbers,
  exportEvidence,
  formatClock,
  formatDay,
  type Answer,
  type EvidenceClip,
  type Recording,
} from "@/lib/investigation";
import { samplePlayback } from "@/lib/sample-investigation";
import type { Playback } from "@/lib/types";

/** `request` changes at each click, so choosing the same clip again replays it. */
export type ClipSelection = { turnId: string; clipId: string; request: number; time?: number };

function ClipCard({
  clip,
  number,
  recording,
  timeZone,
  selected,
  deleted,
  onSelect,
  review,
  variant = "legacy",
}: {
  clip: EvidenceClip;
  number?: number;
  recording?: Recording;
  timeZone: string;
  selected: boolean;
  deleted: boolean;
  onSelect: () => void;
  review?: Review;
  variant?: "legacy" | "citation" | "tile";
}) {
  const tile = variant === "tile";
  return (
    <li className={tile ? "min-w-0" : undefined}>
      <button
        type="button"
        aria-pressed={selected}
        disabled={deleted}
        onClick={onSelect}
        className={cn(
          "group flex w-full gap-3 rounded-lg border text-left transition-colors duration-150 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring",
          tile ? "h-full flex-col p-3" : "p-3",
          selected ? "border-primary/30 bg-sage" : "border-transparent hover:bg-muted",
          deleted && "opacity-60",
        )}
      >
        {variant !== "citation" && (
          <span
            className={cn(
              "relative grid shrink-0 place-items-center overflow-hidden rounded-md bg-sidebar text-sidebar-muted",
              tile ? "aspect-video w-full" : "h-[54px] w-24",
            )}
          >
            {recording?.thumbnail_url ? (
              <img
                src={recording.thumbnail_url}
                alt=""
                className="size-full object-contain"
                loading="lazy"
              />
            ) : (
              <Film className="size-6" strokeWidth={1.5} aria-hidden />
            )}
            {tile && (
              <span className="absolute bottom-2 left-2 rounded bg-card px-2 py-1 text-[11px] font-medium text-foreground">
                Recording preview
              </span>
            )}
            {number && (
              <span className="absolute left-1 top-1 grid h-5 min-w-5 place-items-center rounded bg-card px-1 text-[11px] font-semibold tabular-nums text-foreground">
                <span className="sr-only">Evidence </span>
                {number}
              </span>
            )}
          </span>
        )}
        <span className="min-w-0 flex-1">
          <span className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1">
            <span className="break-words text-sm font-semibold">
              {variant === "citation" && number && (
                <span className="mr-2 inline-flex size-5 items-center justify-center rounded bg-sage text-xs text-sage-foreground">
                  {number}
                </span>
              )}
              {recording?.camera_name ?? (deleted ? "Deleted recording" : "Unnamed camera")}
            </span>
            {selected && (
              <span className="inline-flex items-center gap-1 text-xs font-medium text-primary">
                <Play className="size-3" aria-hidden />
                Selected
              </span>
            )}
          </span>
          <span className="mt-1 block text-xs tabular-nums text-muted-foreground">
            {formatClock(clip.t_start_abs, timeZone)}–{formatClock(clip.t_end_abs, timeZone)}
          </span>
          {variant !== "legacy" && (
            <span className="mt-1 block text-xs text-muted-foreground">
              {formatDay(clip.t_start_abs, timeZone)} · {timeZone}
            </span>
          )}
          {clip.caption && (
            <span
              dir="auto"
              className={cn(
                "mt-2 block break-words text-muted-foreground [overflow-wrap:anywhere]",
                variant === "legacy" ? "line-clamp-2 text-xs leading-5" : "text-sm leading-6",
              )}
            >
              {clip.caption}
            </span>
          )}
          {clip.verified === true && (
            <span className="mt-2 block text-xs font-medium text-sage-foreground">
              Checked on the video
            </span>
          )}
        </span>
        {tile && (
          <span className="mt-1 inline-flex items-center gap-1.5 text-xs font-semibold text-primary">
            {deleted ? "Recording unavailable" : "View in player"}
            <ArrowUpRight className="size-3.5" aria-hidden />
          </span>
        )}
      </button>
      {selected && review && (
        <VerdictButtons
          className="px-3 pb-1 pt-2.5"
          label="Is this the right clip?"
          target={clip.id}
          review={review}
        />
      )}
    </li>
  );
}

type Loaded = { videoId: string; revision: number; playback: Playback };

function ClipPlayer({
  clip,
  time,
  request,
  recording,
  sample,
  empty,
  deleted,
}: {
  clip: EvidenceClip | null;
  time?: number;
  request: number;
  recording?: Recording;
  sample: boolean;
  empty: boolean;
  deleted: boolean;
}) {
  const container = useRef<HTMLDivElement>(null);
  const player = useRef<RecordingPlayerHandle>(null);
  const latest = useRef(0);
  const initial = useRef<RecordingPlaybackState | undefined>(undefined);
  const [loaded, setLoaded] = useState<Loaded | null>(null);
  const [error, setError] = useState("");
  const [retry, setRetry] = useState(0);

  useEffect(() => {
    if (!clip) return;
    const startAt =
      typeof time === "number" && Number.isFinite(time) && time >= clip.t_start && time < clip.t_end
        ? time
        : clip.t_start;
    const current = ++latest.current;
    container.current?.scrollIntoView({ block: "nearest" });
    // After an error the private link is renewed instead of reused.
    if (loaded?.videoId === clip.video_id && !error) {
      player.current?.seekTo(startAt, { play: true });
      return;
    }
    setError("");
    const before = player.current?.getPlaybackState();
    (sample ? Promise.resolve(samplePlayback) : api.playback(clip.video_id))
      .then((playback) => {
        if (current !== latest.current) return;
        initial.current = {
          time: startAt,
          paused: false,
          volume: before?.volume ?? 1,
          muted: before?.muted ?? false,
          rate: before?.rate ?? 1,
        };
        setLoaded({ videoId: clip.video_id, revision: current, playback });
      })
      .catch((reason: unknown) => {
        if (current !== latest.current) return;
        setLoaded(null);
        setError(errorMessage(reason));
        notifyError(reason);
      });
    // Only a click or a retry moves the player; its own loading state must not restart it.
  }, [clip, time, request, retry, sample]);

  // A late link must not open a player after the page is left.
  useEffect(
    () => () => {
      latest.current += 1;
    },
    [],
  );

  const ready = clip && loaded?.videoId === clip.video_id ? loaded : null;
  return (
    <div ref={container} className="scroll-mt-4">
      <div className="bg-sidebar">
        {ready ? (
          <RecordingPlayer
            key={ready.revision}
            ref={player}
            src={ready.playback.url}
            poster={ready.playback.thumbnail_url}
            title={recording ? `${recording.title}, ${recording.camera_name}` : "Recording"}
            initialState={initial.current}
            onResumeBlocked={() => toast.info("Press play to watch the clip.")}
            onPlaybackError={(code) => {
              const message =
                code === 3 || code === 4
                  ? "This browser could not play the recording. Open it again, or open the full recording to request an MP4 copy."
                  : "Playback failed. Open the recording again to renew its private link.";
              setError(message);
              toast.error(message);
            }}
          />
        ) : (
          <p className="grid aspect-video place-items-center px-6 text-center text-sm text-sidebar-muted">
            {empty
              ? "No clip to play yet."
              : deleted
                ? "These recordings were deleted."
                : clip && !error
                  ? "Opening the recording…"
                  : "Choose a clip to play it from its start."}
          </p>
        )}
      </div>
      {error && (
        <div className="flex flex-wrap items-center gap-3 px-5 pt-4">
          <p role="alert" className="field-error min-w-0 flex-1 basis-56">
            {error}
          </p>
          <Button variant="outline" size="sm" onClick={() => setRetry((n) => n + 1)}>
            Open again
          </Button>
        </div>
      )}
      {clip && !sample && (
        <div className="px-5 pt-4">
          <Link href={`/library/${clip.video_id}`} className="subtle-link">
            Open full recording
          </Link>
        </div>
      )}
    </div>
  );
}

function ExportButton({ queryId }: { queryId: string }) {
  const [busy, setBusy] = useState(false);
  async function run() {
    setBusy(true);
    try {
      await exportEvidence(queryId);
      toast.success("Evidence exported. The export was added to the audit log.");
    } catch (error) {
      notifyError(error);
    } finally {
      setBusy(false);
    }
  }
  return (
    <Button
      variant="outline"
      size="sm"
      disabled={busy}
      onClick={() => void run()}
      title="Download the cited clips and a report"
    >
      <Download className="size-3.5" />
      {busy ? "Cutting clips…" : "Export"}
    </Button>
  );
}

type EvidenceViewProps = {
  turnId: string | null;
  answer: Answer | null;
  recordings: Record<string, Recording>;
  selection: ClipSelection | null;
  sample: boolean;
  /** Read from history: a recording without a name was deleted since. */
  stored?: boolean;
  review?: Review;
  onClip: (clipId: string) => void;
};

function zoneOf(clip: EvidenceClip, answer: Answer, recordings: Record<string, Recording>) {
  return recordings[clip.video_id]?.timezone ?? answer.plan.time_range?.timezone ?? "UTC";
}

export function AdditionalEvidence({
  turnId,
  answer,
  recordings,
  selection,
  stored = false,
  onClip,
}: Omit<EvidenceViewProps, "sample" | "review">) {
  if (!answer || !allClips(answer).length) return null;
  const clips = answer.other_evidence;
  const selected = selection?.turnId === turnId ? selection.clipId : null;
  const isDeleted = (videoId: string) => stored && !recordings[videoId];
  return (
    <section className="panel mt-6 min-w-0" aria-labelledby="additional-evidence-title">
      <div className="panel-header flex-wrap gap-3">
        <div>
          <h2 id="additional-evidence-title" className="panel-title">
            Additional matches{" "}
            <span className="ml-2 text-sm font-normal tabular-nums text-muted-foreground">
              {clips.length}
            </span>
          </h2>
          <p className="panel-description">
            Retrieved during this investigation, not cited in the answer. Select a clip to view it
            in the player.
          </p>
        </div>
      </div>
      {clips.length ? (
        <ul className="grid items-start gap-3 p-3 sm:grid-cols-2 xl:grid-cols-3 2xl:grid-cols-4">
          {clips.map((clip) => (
            <ClipCard
              key={clip.id}
              clip={clip}
              recording={recordings[clip.video_id]}
              timeZone={zoneOf(clip, answer, recordings)}
              selected={selected === clip.id}
              deleted={isDeleted(clip.video_id)}
              onSelect={() => onClip(clip.id)}
              variant="tile"
            />
          ))}
        </ul>
      ) : (
        <p className="px-6 py-5 text-sm text-muted-foreground">
          All returned clips are cited in the answer.
        </p>
      )}
      <details className="border-t" key={turnId}>
        <summary className="cursor-pointer rounded px-6 py-4 text-sm font-medium text-primary focus-visible:outline focus-visible:outline-2 focus-visible:outline-ring">
          Explore timeline
        </summary>
        <p className="px-5 pb-3 text-xs leading-5 text-muted-foreground">
          Numbered markers are cited evidence; outlined play markers are additional matches. Dark
          green marks your selection. Rows separate clips whose markers overlap.
        </p>
        <EvidenceTimeline
          answer={answer}
          recordings={recordings}
          selectedClip={selected}
          onClip={onClip}
          isDeleted={isDeleted}
        />
      </details>
    </section>
  );
}

export function EvidencePanel({
  turnId,
  answer,
  recordings,
  selection,
  sample,
  stored = false,
  review,
  onClip,
  separateAdditional = false,
}: EvidenceViewProps & { separateAdditional?: boolean }) {
  const { user } = useAuth();
  const isDeleted = (videoId: string) => stored && !recordings[videoId];
  const clips = answer ? allClips(answer) : [];
  const clip =
    (selection?.turnId === turnId && clips.find((item) => item.id === selection?.clipId)) || null;
  const numbers = answer ? citationNumbers(answer) : new Map<string, number>();
  const selectedZone = clip && answer ? zoneOf(clip, answer, recordings) : null;
  const groups = answer
    ? [
        { title: "Cited evidence", items: answer.citations },
        ...(!separateAdditional
          ? [
              {
                title: answer.citations.length ? "Other clips found" : "Closest clips found",
                items: answer.other_evidence,
              },
            ]
          : []),
      ].filter((group) => group.items.length)
    : [];
  return (
    <section
      aria-labelledby="evidence-title"
      className={cn(
        "panel min-w-0",
        separateAdditional &&
          "flex flex-col overflow-hidden xl:h-[calc(100dvh-12rem)] xl:min-h-[34rem]",
      )}
    >
      <div className="flex shrink-0 items-start justify-between gap-4 border-b px-5 py-4">
        <div className="min-w-0">
          <h2 id="evidence-title" className="panel-title">
            Evidence
          </h2>
          <p className="panel-description">
            {clip && selectedZone
              ? `${recordings[clip.video_id]?.camera_name ?? "Recording"} · ${formatDay(clip.t_start_abs, selectedZone)}`
              : clips.length
                ? `${clips.length} clips available · choose one to play`
                : answer
                  ? "No clip was found for this answer"
                  : "The clips behind an answer appear here"}
          </p>
        </div>
        {review &&
          clips.length > 0 &&
          !clips.some((item) => isDeleted(item.video_id)) &&
          user?.permissions.includes("evidence:export") && (
            <ExportButton key={review.queryId} queryId={review.queryId} />
          )}
      </div>
      <div className="shrink-0">
        <ClipPlayer
          key={sample ? "sample" : "live"}
          clip={clip}
          time={selection?.time}
          request={selection?.request ?? 0}
          recording={clip ? recordings[clip.video_id] : undefined}
          sample={sample}
          empty={!clips.length}
          deleted={clips.every((item) => isDeleted(item.video_id))}
        />
      </div>
      <div
        className={cn(
          "min-h-0",
          separateAdditional && "flex-1 xl:overflow-y-auto xl:overscroll-contain",
        )}
      >
        {separateAdditional && clip && selectedZone && (
          <div className="border-b px-5 py-4">
            <p className="text-xs font-semibold text-primary">
              {numbers.has(clip.id)
                ? `Cited evidence ${numbers.get(clip.id)}`
                : "Additional match · not cited"}
            </p>
            <p className="mt-2 text-sm font-semibold tabular-nums">
              {formatClock(clip.t_start_abs, selectedZone)}–
              {formatClock(clip.t_end_abs, selectedZone)}
            </p>
            <p className="mt-1 text-xs text-muted-foreground">{selectedZone} time</p>
            <p dir="auto" className="mt-3 break-words text-sm leading-6 [overflow-wrap:anywhere]">
              {clip.caption || "No description is available for this clip."}
            </p>
            {!numbers.has(clip.id) && review && (
              <VerdictButtons
                className="mt-4"
                label="Is this the right clip?"
                target={clip.id}
                review={review}
              />
            )}
          </div>
        )}
        {answer && clips.length > 0 && (
          <>
            <div className="space-y-5 px-2.5 py-5">
              {groups.map((group) => (
                <div key={group.title}>
                  <h3 className="mb-1.5 flex items-center justify-between px-2.5 text-xs font-semibold">
                    {group.title}
                    <span className="font-normal tabular-nums text-muted-foreground">
                      {group.items.length}
                    </span>
                  </h3>
                  <ul className="space-y-1">
                    {group.items.map((item) => (
                      <ClipCard
                        key={item.id}
                        clip={item}
                        number={numbers.get(item.id)}
                        recording={recordings[item.video_id]}
                        timeZone={zoneOf(item, answer, recordings)}
                        selected={clip?.id === item.id}
                        deleted={isDeleted(item.video_id)}
                        onSelect={() => onClip(item.id)}
                        review={review}
                        variant={separateAdditional ? "citation" : "legacy"}
                      />
                    ))}
                  </ul>
                </div>
              ))}
              {separateAdditional && !answer.citations.length && (
                <p className="px-2.5 text-sm leading-6 text-muted-foreground">
                  This answer has no cited clips. Any additional matches are available below the
                  conversation.
                </p>
              )}
              {!separateAdditional &&
                clips.some((item) => recordings[item.video_id]?.thumbnail_url) && (
                  <p className="field-help px-2.5">
                    Images show the recording in general, not the exact moment of the clip.
                  </p>
                )}
            </div>
            {!separateAdditional && (
              <EvidenceTimeline
                key={turnId}
                answer={answer}
                recordings={recordings}
                selectedClip={clip?.id ?? null}
                onClip={onClip}
                isDeleted={isDeleted}
              />
            )}
          </>
        )}
      </div>
    </section>
  );
}
