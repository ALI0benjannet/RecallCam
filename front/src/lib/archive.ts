import type { CameraDay } from "./types";

/** Work in absolute milliseconds. Midnight boundaries were resolved in the captured zone. */
export function timeline(day: CameraDay) {
  const from = Date.parse(day.start);
  const until = Date.parse(day.end);
  const clips = day.clips
    .map((clip) => ({
      ...clip,
      original: Date.parse(clip.start),
      begin: Math.max(from, Date.parse(clip.start)),
      finish: Math.min(until, Date.parse(clip.end)),
    }))
    .filter((clip) => clip.finish > clip.begin)
    .sort((a, b) => a.begin - b.begin);
  const spans: { begin: number; finish: number }[] = [];
  let indexed = 0,
    failed = 0,
    active = 0;
  for (const clip of clips) {
    const previous = spans.at(-1);
    if (previous && previous.finish >= clip.begin)
      previous.finish = Math.max(previous.finish, clip.finish);
    else spans.push({ begin: clip.begin, finish: clip.finish });
    if (clip.indexing_status === "succeeded") indexed++;
    else if (clip.indexing_status === "failed") failed++;
    else if (clip.indexing_status !== "not_indexed") active++;
  }
  const recorded = spans.reduce((total, span) => total + span.finish - span.begin, 0);
  return { from, until, clips, spans, recorded, indexed, failed, active };
}

export type Timeline = ReturnType<typeof timeline>;

/** Never silently jump across a gap. If sessions overlap, continue the current one. */
export function clipAt(clips: Timeline["clips"], instant: number, preferred?: string) {
  const covers = (clip: Timeline["clips"][number]) =>
    clip.begin <= instant && instant < clip.finish;
  return clips.find((c) => c.video_id === preferred && covers(c)) ?? clips.find(covers);
}
