import assert from "node:assert/strict";
import test from "node:test";
import {
  SAMPLE_RATE,
  StreamingResampler,
  hasSpeech,
  resamplePcm,
} from "../src/lib/speech/audio.ts";

test("microphone input is resampled to mono 16 kHz PCM", () => {
  const input = Float32Array.from({ length: 480 }, (_, i) => i / 480);
  const output = resamplePcm(input, 48_000, SAMPLE_RATE);
  assert.equal(SAMPLE_RATE, 16_000);
  assert.equal(output.length, 160);
  assert.equal(output[0], input[0]);
  assert.ok(Math.abs(output[1] - input[3]) < 1e-6);
  assert.deepEqual(Array.from(resamplePcm(new Float32Array(0), 48_000)), []);

  const sameRate = resamplePcm(input, SAMPLE_RATE);
  assert.notEqual(sameRate, input);
  assert.deepEqual(Array.from(sameRate), Array.from(input));
});

test("streaming resampling preserves phase across audio callback boundaries", () => {
  const input = Float32Array.from({ length: 4410 }, (_, i) => Math.sin(i / 7));
  const expected = resamplePcm(input, 44_100, SAMPLE_RATE);
  const resampler = new StreamingResampler(44_100, SAMPLE_RATE);
  const parts = [resampler.push(input.slice(0, 913)), resampler.push(input.slice(913))];
  const actual = new Float32Array(parts.reduce((sum, part) => sum + part.length, 0));
  let offset = 0;
  for (const part of parts) {
    actual.set(part, offset);
    offset += part.length;
  }
  assert.equal(actual.length, expected.length);
  for (let i = 0; i < expected.length; i += 1) {
    assert.ok(Math.abs(actual[i] - expected[i]) < 1e-5, `sample ${i}`);
  }
  assert.throws(() => new StreamingResampler(0), /positive/);
});

test("energy detection skips silence while accepting speech-level audio", () => {
  const silence = new Float32Array(16_000);
  const quiet = Float32Array.from({ length: 16_000 }, (_, i) => 0.002 * Math.sin(i / 8));
  const speech = Float32Array.from({ length: 16_000 }, (_, i) => 0.1 * Math.sin(i / 8));
  assert.equal(hasSpeech(silence), false);
  assert.equal(hasSpeech(quiet), false);
  assert.equal(hasSpeech(speech), true);
  assert.equal(hasSpeech(speech, 0.5), false);
  assert.equal(hasSpeech(new Float32Array(0)), false);
});
