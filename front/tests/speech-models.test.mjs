import assert from "node:assert/strict";
import test from "node:test";
import { modelCandidates, modelDtype, SPEECH_MODELS } from "../src/lib/speech/models.ts";

test("speech defaults to multilingual Whisper Base with a Tiny fallback", () => {
  assert.deepEqual(
    SPEECH_MODELS.map((model) => model.id),
    ["onnx-community/whisper-base", "Xenova/whisper-tiny"],
  );
  assert.deepEqual(
    modelCandidates(false).map(({ model, device }) => [model.id, device]),
    [
      ["onnx-community/whisper-base", "wasm"],
      ["Xenova/whisper-tiny", "wasm"],
    ],
  );
});

test("WebGPU is preferred first, then WASM CPU, before falling back to Tiny", () => {
  assert.deepEqual(
    modelCandidates(true).map(({ model, device }) => [model.id, device]),
    [
      ["onnx-community/whisper-base", "webgpu"],
      ["onnx-community/whisper-base", "wasm"],
      ["Xenova/whisper-tiny", "wasm"],
    ],
  );
  assert.deepEqual(modelDtype("webgpu"), { encoder_model: "q4", decoder_model_merged: "q4" });
  assert.deepEqual(modelDtype("wasm"), { encoder_model: "q8", decoder_model_merged: "q8" });
});
