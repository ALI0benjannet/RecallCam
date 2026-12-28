import assert from "node:assert/strict";
import test from "node:test";
import { timeline, clipAt } from "../src/lib/archive.ts";

const midnight = Date.parse("2026-03-08T05:00:00Z");
const iso = (s) => new Date(midnight + s * 1000).toISOString();
const clip = (video_id, start, end, indexing_status = "not_indexed") => ({
  video_id,
  start: iso(start),
  end: iso(end),
  indexing_status,
});
const day = (clips) => timeline({ start: iso(0), end: iso(23 * 3600), clips });

test("camera days clamp footage and preserve the original playback offset", () => {
  const plan = day([clip("end", 23 * 3600 - 10, 23 * 3600 + 110), clip("start", -90, 30)]);
  assert.equal(plan.recorded, 40000);
  assert.equal(plan.until - plan.from, 23 * 3600000);
  assert.equal(plan.from - clipAt(plan.clips, plan.from).original, 90000);
  assert.equal(clipAt(plan.clips, plan.until), undefined);
});
test("overlaps count once, gaps stay empty, and exact boundaries advance", () => {
  const plan = day([
    clip("a", 0, 120, "succeeded"),
    clip("b", 120, 240, "running"),
    clip("c", 300, 330, "failed"),
    clip("d", 310, 345),
  ]);
  assert.equal(plan.recorded, 285000);
  assert.equal(plan.spans.length, 2);
  assert.equal(clipAt(plan.clips, midnight + 120000).video_id, "b");
  assert.equal(clipAt(plan.clips, midnight + 241000), undefined);
  assert.equal(clipAt(plan.clips, midnight + 320000, "d").video_id, "d");
  assert.deepEqual([plan.indexed, plan.failed, plan.active], [1, 1, 1]);
});
