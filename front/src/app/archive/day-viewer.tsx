"use client";

import Link from "next/link";
import { type RefObject, useEffect, useMemo, useRef, useState } from "react";
import { ArrowUpRight, ChevronLeft, ChevronRight } from "lucide-react";
import { toast } from "sonner";
import { notifyError } from "@/components/feedback";
import { IndexingStatus } from "@/components/indexing-action";
import {
  RecordingPlayer,
  type RecordingPlayerHandle,
  type RecordingPlaybackState,
} from "@/components/recording-player";
import { Button } from "@/components/ui/button";
import { api, errorMessage } from "@/lib/api-client";
import { clipAt, type Timeline } from "@/lib/archive";
import type { Playback } from "@/lib/types";

export function Coverage({ plan }: { plan: Timeline }) {
  return (
    <div aria-hidden="true" className="relative h-2 overflow-hidden rounded-sm bg-muted">
      {plan.spans.map((span) => (
        <span
          key={span.begin}
          className="absolute inset-y-0 min-w-px bg-primary"
          style={{
            left: ((span.begin - plan.from) / (plan.until - plan.from)) * 100 + "%",
            width: ((span.finish - span.begin) / (plan.until - plan.from)) * 100 + "%",
          }}
        />
      ))}
    </div>
  );
}

type Segment = Timeline["clips"][number];

function ClipPlayer({
  player,
  clip,
  start,
  title,
  next,
  progress,
  renew,
}: {
  player: RefObject<RecordingPlayerHandle | null>;
  clip: Segment;
  start: RecordingPlaybackState;
  title: string;
  next: () => void;
  progress: (ms: number) => void;
  renew: (state: RecordingPlaybackState) => void;
}) {
  const [playback, setPlayback] = useState<Playback | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    let current = true;
    api
      .playback(clip.video_id)
      .then((result) => {
        if (current) setPlayback(result);
      })
      .catch((err: unknown) => {
        if (current) {
          setError(errorMessage(err));
          notifyError(err);
        }
      });
    return () => {
      current = false;
    };
  }, [clip.video_id]);
  return (
    <div className="flex aspect-video w-full items-center justify-center overflow-hidden rounded-lg bg-sidebar text-sidebar-foreground">
      {error ? (
        <div className="p-5 text-center text-sm" role="alert">
          <p>{error}</p>
          <Button
            className="mt-3"
            variant="secondary"
            size="sm"
            onClick={() => renew(player.current?.getPlaybackState() ?? start)}
          >
            Reload clip
          </Button>
        </div>
      ) : playback ? (
        <RecordingPlayer
          ref={player}
          src={playback.url}
          poster={playback.thumbnail_url}
          title={title}
          initialState={start}
          onResumeBlocked={() => toast.info("Press Play to continue watching.")}
          onPlaybackError={() => {
            setError(
              "Could not play this clip. Reload it or open the recording for playback options.",
            );
            toast.error("Clip playback failed.");
          }}
          onEnded={next}
          onPosition={(seconds) => progress(clip.original + Math.round(seconds * 1000))}
        />
      ) : (
        <p role="status" className="text-sm">
          Opening private footage…
        </p>
      )}
    </div>
  );
}

export function DayViewer({ plan, zone, name }: { plan: Timeline; zone: string; name: string }) {
  const format = useMemo(
    () =>
      new Intl.DateTimeFormat("en-GB", {
        timeZone: zone,
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
        hourCycle: "h23",
        timeZoneName: "shortOffset",
      }),
    [zone],
  );
  const first = plan.clips[0];
  const [position, setPosition] = useState(first.begin);
  const [selection, setSelection] = useState({
    id: first.video_id,
    revision: 0,
    state: {
      time: (first.begin - first.original) / 1000,
      paused: true,
      volume: 1,
      muted: false,
      rate: 1,
    },
  });
  const index = plan.clips.findIndex((c) => c.video_id === selection.id);
  const active = plan.clips[index];
  const [notice, setNotice] = useState("");
  const [cursor, setCursor] = useState<number | null>(null);
  const player = useRef<RecordingPlayerHandle>(null);
  const current = cursor ?? position;

  function select(clip: Segment, instant = clip.begin, play = false) {
    const previous = player.current?.getPlaybackState() ?? selection.state;
    const state = { ...previous, time: (instant - clip.original) / 1000, paused: !play };
    setNotice("");
    setPosition(instant);
    if (active?.video_id === clip.video_id && player.current) {
      player.current.seekTo(state.time, { play });
    } else {
      setSelection({ id: clip.video_id, revision: selection.revision + 1, state });
    }
  }

  function seek(instant: number) {
    setCursor(null);
    const clip = clipAt(plan.clips, instant, selection.id);
    if (clip) select(clip, instant, player.current?.getPlaybackState()?.paused === false);
    else {
      player.current?.pause();
      setNotice("No footage at " + format.format(instant) + ". Choose a recorded interval.");
    }
  }

  function advance() {
    const following = plan.clips.find((c) => c.begin <= active.finish && c.finish > active.finish);
    if (following) select(following, active.finish, true);
    else if (plan.clips.some((c) => c.begin > active.finish))
      setNotice("Recording gap. Choose the next clip to continue.");
    else setNotice("End of available footage.");
  }

  if (!active) return <Button onClick={() => select(first)}>Open first available clip</Button>;
  return (
    <div className="grid gap-5 border-t bg-muted/25 p-4 sm:p-6 xl:grid-cols-[minmax(0,1fr)_19rem]">
      <div className="min-w-0">
        <ClipPlayer
          key={selection.id + ":" + selection.revision}
          clip={active}
          player={player}
          start={selection.state}
          title={name + " · " + format.format(active.begin)}
          renew={(state) => setSelection({ ...selection, revision: selection.revision + 1, state })}
          next={advance}
          progress={(ms) => {
            if (ms >= active.finish && Date.parse(active.end) > plan.until) {
              player.current?.pause();
              setPosition(plan.until - 1);
              setNotice("End of this camera day.");
            } else setPosition(Math.min(active.finish - 1, Math.max(ms, active.begin)));
          }}
        />
        <div className="mt-4 flex flex-wrap justify-between gap-2 text-xs">
          <span className="font-semibold tabular-nums">{format.format(current)}</span>
          <span className="text-muted-foreground">Green marks recorded time · {zone}</span>
        </div>
        <div className="relative my-2 flex h-8 items-center">
          <div className="w-full">
            <Coverage plan={plan} />
          </div>
          <input
            type="range"
            min={plan.from}
            max={plan.until - 1}
            step={1000}
            value={current}
            aria-label="Seek by camera time"
            aria-valuetext={format.format(current)}
            className="absolute inset-0 h-8 w-full cursor-pointer appearance-none bg-transparent accent-primary focus-visible:outline-2 focus-visible:outline-primary"
            onChange={(e) => setCursor(e.currentTarget.valueAsNumber)}
            onPointerUp={(e) => seek(e.currentTarget.valueAsNumber)}
            onPointerCancel={() => setCursor(null)}
            onKeyUp={(e) => {
              if (cursor !== null) seek(e.currentTarget.valueAsNumber);
            }}
            onBlur={() => setCursor(null)}
          />
        </div>
        <div className="flex justify-between text-xs tabular-nums text-muted-foreground">
          {[0, 1, 2, 3, 4].map((i) => (
            <span key={i}>
              {i === 4
                ? "24:00"
                : format.format(plan.from + ((plan.until - plan.from) * i) / 4).slice(0, 5)}
            </span>
          ))}
        </div>
        {notice && (
          <p className="mt-3 text-sm text-muted-foreground" role="status">
            {notice}
          </p>
        )}
      </div>
      <div className="min-w-0 space-y-4">
        <div className="flex items-center justify-between">
          <h3 className="panel-title">
            Clip {index + 1} of {plan.clips.length}
          </h3>
          <div className="flex gap-2">
            <Button
              variant="outline"
              size="icon-sm"
              aria-label="Previous clip"
              disabled={index === 0}
              onClick={() => select(plan.clips[index - 1])}
            >
              <ChevronLeft />
            </Button>
            <Button
              variant="outline"
              size="icon-sm"
              aria-label="Next clip"
              disabled={index === plan.clips.length - 1}
              onClick={() => select(plan.clips[index + 1])}
            >
              <ChevronRight />
            </Button>
          </div>
        </div>
        <label className="block text-xs text-muted-foreground">
          Jump to recording
          <select
            className="mt-2 h-10 w-full rounded-md border bg-card px-2 text-[13px] text-foreground"
            value={active.video_id}
            onChange={(e) => select(plan.clips[e.target.selectedIndex])}
          >
            {plan.clips.map((clip, n) => (
              <option key={clip.video_id} value={clip.video_id}>
                {n + 1} · {format.format(clip.begin)} –{" "}
                {clip.finish === plan.until ? "24:00:00" : format.format(clip.finish)}
              </option>
            ))}
          </select>
        </label>
        <IndexingStatus status={active.indexing_status} />
        <div>
          <Button asChild variant="outline" size="sm">
            <Link href={"/library/" + active.video_id}>
              Open recording
              <ArrowUpRight />
            </Link>
          </Button>
        </div>
      </div>
    </div>
  );
}
