import assert from "node:assert/strict";
import { test } from "node:test";
import { answerParts, timestampTargets } from "../src/lib/answer-timestamps.ts";

const clip = (changes = {}) => ({
  id: "c1",
  video_id: "hall",
  t_start: 0,
  t_end: 164,
  t_start_abs: "2026-12-21T15:36:20Z",
  t_end_abs: "2026-12-21T15:39:04Z",
  clip: { camera_id: "camera" },
  verified: null,
  caption: "Fixture",
  ...changes,
});
const tunis = () => "Africa/Tunis";
const clocks = (text, clips = [clip()]) =>
  answerParts(text, clips, tunis).filter((p) => p.kind === "timestamp");

test("different times on the same summary seek to different recording positions", () => {
  const parts = clocks("Entered at 16:36:28 [c1]. Later walked at 16:38:36 [c1].");
  assert.deepEqual(
    parts.map((p) => p.targets[0].time),
    [8, 136],
  );
});

test("a short clip uses its original-recording offset, not a clip-local offset", () => {
  const parts = clocks("Seen at 16:36:32 [c1].", [
    clip({
      t_start: 8,
      t_end: 18,
      t_start_abs: "2026-12-21T15:36:28Z",
      t_end_abs: "2026-12-21T15:36:38Z",
    }),
  ]);
  assert.equal(parts[0].targets[0].time, 12);
});

test("each sentence uses its own source, with explicit choices for ambiguous sources", () => {
  const sources = [clip(), clip({ id: "c2", video_id: "other" })];
  const distinct = clocks("Entered at 16:36:28 [c1]. Exited at 16:36:28 [c2].", sources);
  assert.deepEqual(
    distinct.map((p) => p.targets.map((t) => t.videoId)),
    [["hall"], ["other"]],
  );
  assert.equal(clocks("Seen at 16:36:28 [c1][c2].", sources)[0].targets.length, 2);
});

test("out-of-range, unknown, uncited, invalid and 12-hour clock times remain plain text", () => {
  for (const text of [
    "At 15:00:00 [c1].",
    "At 16:36:28 [c8].",
    "At 16:36:28.",
    "At 26:36:28 [c1].",
    "At 16:99:28 [c1].",
    "At 4:36 pm [c1].",
    "At 16:39:04 [c1].",
  ])
    assert.equal(clocks(text).length, 0, text);
});

test("minute precision, French h notation and Arabic/Persian digits use the camera clock", () => {
  assert.equal(clocks("At 16:36 [c1].")[0].targets[0].time, 0);
  assert.equal(clocks("À 16h36:28 [c1].")[0].targets[0].time, 8);
  assert.equal(clocks("ظهر عند ١٦:٣٦:٢٨ [c1].")[0].targets[0].time, 8);
  assert.equal(clocks("ظهر عند ۱۶:۳۶:۲۸ [c1].")[0].targets[0].time, 8);
});

test("midnight rolls to the next camera date", () => {
  const target = timestampTargets(
    "00:00:05",
    [clip({ t_end: 30, t_start_abs: "2026-12-21T22:59:50Z", t_end_abs: "2026-12-21T23:00:20Z" })],
    tunis,
  );
  assert.equal(target[0].time, 15);
});

test("repeated DST clock hours require choosing the actual instant; nonexistent hours do not link", () => {
  const ny = () => "America/New_York";
  const fall = clip({
    t_end: 10800,
    t_start_abs: "2026-11-01T04:30:00Z",
    t_end_abs: "2026-11-01T07:30:00Z",
  });
  assert.equal(timestampTargets("01:30:00", [fall], ny).length, 2);
  const spring = clip({
    t_end: 10800,
    t_start_abs: "2026-03-08T06:00:00Z",
    t_end_abs: "2026-03-08T09:00:00Z",
  });
  assert.equal(timestampTargets("02:30:00", [spring], ny).length, 0);
});

test("overlapping sources from the same video do not create duplicate menu entries", () => {
  const narrow = clip({
    id: "c2",
    t_start: 8,
    t_end: 18,
    t_start_abs: "2026-12-21T15:36:28Z",
    t_end_abs: "2026-12-21T15:36:38Z",
  });
  const targets = timestampTargets("16:36:32", [clip(), narrow], tunis);
  assert.equal(targets.length, 1);
  assert.equal(targets[0].clipId, "c2");
});

test("multi-day evidence does not silently choose one date for an ambiguous clock", () => {
  const long = clip({ t_end: 86400 + 164, t_end_abs: "2026-12-22T15:39:04Z" });
  assert.equal(timestampTargets("16:36:28", [long], tunis).length, 2);
});

test("render tokens preserve the original prose and unsupported clock values", () => {
  const text = "... At 16:36:28 [c1]. Count 3.5; 99:99 [c1]!";
  assert.equal(
    answerParts(text, [clip()], tunis)
      .map((p) => p.text)
      .join(""),
    text,
  );
  assert.equal(timestampTargets("16:36:28", [clip()], () => "invalid/zone").length, 0);
});
