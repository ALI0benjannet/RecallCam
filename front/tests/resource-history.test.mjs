import assert from "node:assert/strict";
import test from "node:test";
import { resourceSegments } from "../src/lib/resource-history.ts";

test("resource charts keep missing samples and collector gaps open", () => {
  const segments = resourceSegments(
    [
      { time: 0, value: 0 },
      { time: 10000, value: null },
      { time: 20000, value: 50 },
      { time: 30000, value: 100 },
      { time: 200000, value: 10 },
    ],
    100,
  );
  assert.deepEqual(
    segments.map((segment) => segment.length),
    [1, 2, 1],
  );
  assert.equal(segments[0][0].y, 124); // A known zero remains a real sample.
  assert.equal(segments[1][1].y, 6);
  assert.deepEqual(resourceSegments([{ time: 0, value: null }], 1), []);
});
