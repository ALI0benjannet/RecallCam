import assert from "node:assert/strict";
import test from "node:test";
import { SpeechTranscriber } from "../src/lib/speech/session.ts";

const tick = () => new Promise((resolve) => setTimeout(resolve, 0));

function speech(seconds, sampleRate = 100) {
  const length = Math.round(seconds * sampleRate);
  return Float32Array.from({ length }, (_, i) => 0.1 * Math.sin(i / 4));
}

function silence(seconds, sampleRate = 100) {
  return new Float32Array(Math.round(seconds * sampleRate));
}

test("rolling chunks run one inference at a time and strip overlap duplicates", async () => {
  const calls = [];
  const additions = [];
  const resolvers = [];
  let concurrent = 0;
  let maxConcurrent = 0;
  let inferenceEvents = [];
  const transcriber = new SpeechTranscriber({
    sampleRate: 100,
    chunkSeconds: 1,
    overlapSeconds: 0.25,
    minTailSeconds: 0.1,
    transcribe: (pcm, overlap) => {
      calls.push({ length: pcm.length, overlap });
      concurrent += 1;
      maxConcurrent = Math.max(maxConcurrent, concurrent);
      return new Promise((resolve) => {
        resolvers.push((text) => {
          concurrent -= 1;
          resolve(text);
        });
      });
    },
    onTranscript: (addition) => additions.push(addition),
    onInferenceChange: (active) => inferenceEvents.push(active),
  });

  transcriber.push(speech(1));
  await tick();
  assert.deepEqual(calls, [{ length: 100, overlap: false }]);
  transcriber.push(speech(0.5));
  assert.equal(calls.length, 1, "no second inference overlaps the first");
  assert.equal(transcriber.busy, true);

  resolvers[0]("Find the red backpack");
  await tick();
  assert.deepEqual(additions, ["Find the red backpack"]);
  assert.equal(calls.length, 1);

  transcriber.push(speech(0.25));
  await tick();
  assert.deepEqual(calls[1], { length: 100, overlap: true });
  resolvers[1]("Red backpack near the gate.");
  await tick();
  assert.deepEqual(additions, ["Find the red backpack", "near the gate."]);
  assert.equal(maxConcurrent, 1);
  assert.deepEqual(inferenceEvents, [true, false, true, false]);

  await transcriber.finish();
  assert.equal(calls.length, 2, "only the shared overlap remained");
});

test("stopping flushes the final short chunk and resolves after its result", async () => {
  const calls = [];
  const additions = [];
  let finish;
  const transcriber = new SpeechTranscriber({
    sampleRate: 100,
    chunkSeconds: 1,
    overlapSeconds: 0.25,
    minTailSeconds: 0.1,
    transcribe: (pcm, overlap) => {
      calls.push({ length: pcm.length, overlap });
      return new Promise((resolve) => {
        finish = resolve;
      });
    },
    onTranscript: (addition) => additions.push(addition),
  });
  transcriber.push(speech(0.5));
  const done = transcriber.finish();
  await tick();
  assert.deepEqual(calls, [{ length: 50, overlap: false }]);
  finish("  hello there  ");
  await done;
  assert.deepEqual(additions, ["hello there"]);
});

test("silent chunks never reach the model", async () => {
  const calls = [];
  const transcriber = new SpeechTranscriber({
    sampleRate: 100,
    chunkSeconds: 1,
    overlapSeconds: 0.25,
    minTailSeconds: 0.1,
    transcribe: async () => {
      calls.push("called");
      return "noise";
    },
  });
  transcriber.push(silence(2.2));
  await transcriber.finish();
  assert.deepEqual(calls, []);
});

test("streamed partial tokens preview deduplicated text before final commit", async () => {
  const previews = [];
  const additions = [];
  let partial;
  const transcriber = new SpeechTranscriber({
    sampleRate: 100,
    chunkSeconds: 1,
    overlapSeconds: 0.25,
    minTailSeconds: 0.1,
    transcribe: (_pcm, _overlap, onPartial) => {
      partial = onPartial;
      return new Promise(() => {});
    },
    onTranscript: (addition) => additions.push(addition),
    onPartial: (addition) => previews.push(addition),
  });
  transcriber.push(speech(1));
  await tick();
  partial?.("  Find");
  partial?.(" Find the red");
  partial?.(" Find the red backpack");
  assert.deepEqual(previews, ["Find", "Find the red", "Find the red backpack"]);
  assert.deepEqual(additions, []);
  transcriber.cancel();
  assert.equal(previews.at(-1), "");
});

test("inference failure reports once and stops the session", async () => {
  const errors = [];
  const calls = [];
  const transcriber = new SpeechTranscriber({
    sampleRate: 100,
    chunkSeconds: 1,
    overlapSeconds: 0.25,
    minTailSeconds: 0.1,
    transcribe: async () => {
      calls.push("called");
      throw new Error("model failed");
    },
    onTranscript: () => assert.fail("failed audio must not add text"),
    onError: (error) => errors.push(error.message),
  });
  transcriber.push(speech(1));
  await tick();
  assert.deepEqual(errors, ["model failed"]);
  transcriber.push(speech(1));
  await transcriber.finish();
  assert.equal(calls.length, 1);
});
