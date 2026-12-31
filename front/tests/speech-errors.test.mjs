import assert from "node:assert/strict";
import test from "node:test";
import { speechErrorMessage } from "../src/lib/speech/errors.ts";

test("microphone permission, device and inference errors have actionable messages", () => {
  assert.match(speechErrorMessage({ name: "NotAllowedError" }), /permission was denied/i);
  assert.match(speechErrorMessage({ name: "NotFoundError" }), /No microphone/i);
  assert.match(speechErrorMessage({ name: "NotReadableError" }), /in use/i);
  assert.equal(
    speechErrorMessage(new Error("Speech model could not be loaded.")),
    "Speech model could not be loaded.",
  );
  assert.match(speechErrorMessage(null), /could not be started/i);
});
