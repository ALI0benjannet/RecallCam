import assert from "node:assert/strict";
import test from "node:test";
import { appendDictation, mergeTranscript } from "../src/lib/speech/transcript.ts";

test("overlapping words from shared audio are not transcribed twice", () => {
  const first = mergeTranscript("", " Find the red backpack", false);
  assert.deepEqual(first, { text: "Find the red backpack", addition: "Find the red backpack" });

  const second = mergeTranscript(first.text, " red backpack near the gate.", true);
  assert.equal(second.text, "Find the red backpack near the gate.");
  assert.equal(second.addition, "near the gate.");
});

test("overlap deduplication handles case, punctuation, accents and Arabic forms", () => {
  const french = mergeTranscript(
    "Où est passé le sac rouge",
    "Le sac rouge, près de la porte.",
    true,
  );
  assert.equal(french.text, "Où est passé le sac rouge près de la porte.");
  assert.equal(french.addition, "près de la porte.");

  const arabic = mergeTranscript("أين ذهب الرجل", "ذهب الرجل إلى الباب", true);
  assert.equal(arabic.text, "أين ذهب الرجل إلى الباب");
  assert.equal(arabic.addition, "إلى الباب");
});

test("full duplicates are ignored and fresh chunks keep repeated words", () => {
  assert.deepEqual(mergeTranscript("the door", "The door.", true), {
    text: "the door",
    addition: "",
  });
  assert.deepEqual(mergeTranscript("the door", "the door", false), {
    text: "the door the door",
    addition: "the door",
  });
  assert.deepEqual(mergeTranscript("", "  ", false), { text: "", addition: "" });
  assert.deepEqual(mergeTranscript("Existing", "", true), {
    text: "Existing",
    addition: "",
  });
});

test("dictation appends to the existing draft without overwriting it", () => {
  assert.equal(
    appendDictation("Find a person", "wearing a red jacket"),
    "Find a person wearing a red jacket",
  );
  assert.equal(
    appendDictation("Find a person ", "wearing a red jacket"),
    "Find a person wearing a red jacket",
  );
  assert.equal(appendDictation("", "  wearing   a red jacket  "), "wearing a red jacket");
  assert.equal(appendDictation("Existing draft", "   "), "Existing draft");
  assert.equal(appendDictation("12345", "abcdef", 10), "12345 abcd");
  assert.equal(appendDictation("12345", "abcdef", 5), "12345");
  assert.equal(appendDictation("سؤال", "إضافي"), "سؤال إضافي");
});
