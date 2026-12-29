import assert from "node:assert/strict";
import test from "node:test";
import { sceneActions } from "../src/lib/scene-reference.ts";

test("missing recording, permissions, load and in-flight requests block scene edits", () => {
  for (const state of [
    [true, undefined, null, false],
    [false, "video", null, false],
    [true, "video", "load", false],
    [true, "video", "generate", false],
    [true, "video", "save", false],
    [true, "video", null, true],
  ]) {
    const actions = sceneActions(null, "draft", ...state);
    assert.ok(actions.disabled);
    assert.ok(!actions.canSave);
  }
});

test("generated drafts and manual edits require save and clearing requires confirmation", () => {
  const state = (text, saved = "Gate") => sceneActions(saved, text, true, "video", null, false);
  assert.equal(state("Gate").canSave, false);
  assert.equal(state("Generated door").canSave, true);
  assert.equal(state("Edited door").canSave, true);
  assert.equal(state("  ", null).canSave, false);
  assert.equal(state("a".repeat(2001)).canSave, false);
  assert.equal(state("").clearing, true);
  assert.equal(state("").canSave, true);
  assert.equal(state("", null).canSave, false);
});
