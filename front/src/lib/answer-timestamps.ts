import { cameraTimeOffsets } from "./media.ts";
import type { EvidenceClip } from "./investigation";

export type TimestampTarget = { clipId: string; videoId: string; time: number; instant: string };
export type AnswerPart =
  | { kind: "text"; text: string }
  | { kind: "citation"; text: string; clip: EvidenceClip }
  | { kind: "timestamp"; text: string; targets: TimestampTarget[] };

const digits = (text: string) =>
  text.replace(/[٠-٩۰-۹]/g, (digit) =>
    String(digit.charCodeAt(0) - (digit >= "۰" ? 0x06f0 : 0x0660)),
  );
const clockPattern =
  "(?<![\\p{L}\\p{N}:])[0-9٠-٩۰-۹]{1,2}[:h][0-9٠-٩۰-۹]{2}(?::[0-9٠-٩۰-۹]{2})?(?![\\p{N}:])";

/** Only link instants supported by the cited clip's camera clock and half-open range. */
export function timestampTargets(
  clock: string,
  clips: EvidenceClip[],
  zoneOf: (videoId: string) => string,
): TimestampTarget[] {
  const match = /^(\d{1,2})[:h](\d{2})(?::(\d{2}))?$/.exec(digits(clock));
  if (!match) return [];
  const [hour, minute, second] = match.slice(1).map((value) => Number(value ?? 0));
  if (hour > 23 || minute > 59 || second > 59) return [];
  const time = `${String(hour).padStart(2, "0")}:${match[2]}:${String(second).padStart(2, "0")}`;
  const precision = match[3] === undefined ? 60_000 : 1000;
  const targets = new Map<string, { target: TimestampTarget; span: number }>();
  for (const clip of clips) {
    const start = Date.parse(clip.t_start_abs),
      end = Date.parse(clip.t_end_abs);
    if (!Number.isFinite(start + end + clip.t_start + clip.t_end) || end <= start) continue;
    try {
      const zone = zoneOf(clip.video_id);
      const date = new Intl.DateTimeFormat("en-GB", {
        timeZone: zone,
        year: "numeric",
        month: "2-digit",
        day: "2-digit",
        calendar: "iso8601",
        numberingSystem: "latn",
      });
      const dayOf = (instant: number) => {
        const parts = Object.fromEntries(date.formatToParts(instant).map((p) => [p.type, p.value]));
        return Date.parse(`${parts.year}-${parts.month}-${parts.day}T00:00:00Z`);
      };
      const first = dayOf(start),
        last = dayOf(end - 1);
      // Bound parsing work on unusually long summary ranges; numeric citations remain usable.
      if (last - first > 31 * 86_400_000) continue;
      for (let day = first; day <= last; day += 86_400_000) {
        const local = `${new Date(day).toISOString().slice(0, 10)}T${time}`;
        for (const offset of cameraTimeOffsets(local, zone)) {
          const instant = Date.parse(local + offset);
          const at = Math.max(start, instant);
          if (at >= end || at >= instant + precision) continue;
          const seconds = clip.t_start + (at - start) / 1000;
          if (seconds < clip.t_start || seconds >= clip.t_end) continue;
          const key = `${clip.video_id}:${at}`;
          const span = end - start;
          if (!targets.has(key) || targets.get(key)!.span > span)
            targets.set(key, {
              target: {
                clipId: clip.id,
                videoId: clip.video_id,
                time: seconds,
                instant: new Date(at).toISOString(),
              },
              span,
            });
        }
      }
    } catch {
      // An invalid camera timezone must never fall back to the browser's local clock.
    }
  }
  return [...targets.values()].map(({ target }) => target);
}

/** Associate times with citations in the same sentence, never unrelated answer sources. */
export function answerParts(
  line: string,
  citations: EvidenceClip[],
  zoneOf: (videoId: string) => string,
): AnswerPart[] {
  const known = new Map(citations.map((clip) => [clip.id, clip]));
  const parts: AnswerPart[] = [];
  for (const sentence of line.split(/(?<=[.!?؟])(?=\s|$)/u)) {
    const ids = new Set([...sentence.matchAll(/\[(c\d+)\]/g)].map((match) => match[1]));
    const sources = citations.filter((clip) => ids.has(clip.id));
    let cursor = 0;
    for (const match of sentence.matchAll(new RegExp(`\\[c\\d+\\]|${clockPattern}`, "gu"))) {
      if (match.index > cursor)
        parts.push({ kind: "text", text: sentence.slice(cursor, match.index) });
      const text = match[0],
        clip = known.get(text.slice(1, -1));
      if (clip) parts.push({ kind: "citation", text, clip });
      else {
        // The answer prompt uses a 24-hour clock; leave unexpected AM/PM prose unlinked.
        const meridiem = /^\s*[ap]\.?m\b/i.test(sentence.slice(match.index + text.length));
        const targets = meridiem ? [] : timestampTargets(text, sources, zoneOf);
        parts.push(targets.length ? { kind: "timestamp", text, targets } : { kind: "text", text });
      }
      cursor = match.index + text.length;
    }
    if (cursor < sentence.length) parts.push({ kind: "text", text: sentence.slice(cursor) });
  }
  return parts;
}
