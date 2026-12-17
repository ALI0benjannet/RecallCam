import type { Answer, Recording, Turn } from "./investigation";
import type { Playback } from "./types";
import sample from "./sample-investigation.json";

/** Invented records. Only shown behind the "Sample data" banner, never mixed with real answers. */
export const sampleTurns: Turn[] = (
  sample.turns as unknown as { answer: Answer; recordings: Record<string, Recording> }[]
).map(({ answer, recordings }) => ({
  id: `sample-${answer.query_id}`,
  question: answer.plan.question,
  step: null,
  outcome: { type: "answer", answer, recordings },
}));

/** A generated clock, so that playback jumps can be checked. It is not footage. */
export const samplePlayback: Playback = {
  url: "/sample/test-pattern.mp4",
  thumbnail_url: null,
  expires_in: 0,
  content_type: "video/mp4",
  rendition: "original",
};
