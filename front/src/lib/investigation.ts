import { openStream, request } from "./api-client";

/** Draft 0.1 of the R08 answer contract, without the audit fields kept on the server. */
export type EvidenceClip = {
  id: string;
  video_id: string;
  /** Seconds from the start of the original recording, for the player. */
  t_start: number;
  t_end: number;
  t_start_abs: string;
  t_end_abs: string;
  clip: { camera_id: string };
  verified: boolean | null;
  caption: string | null;
};
export type Answer = {
  query_id: string;
  status: "ANSWERED" | "NOT_FOUND" | "EVIDENCE_ONLY" | "FAILED";
  text: string;
  plan: {
    question: string;
    language: "en" | "fr" | "ar";
    time_range: { t_start_abs: string; t_end_abs: string; timezone: string } | null;
  };
  citations: EvidenceClip[];
  other_evidence: EvidenceClip[];
  confidence: number | null;
  /** SQL count of a counting (Q2) question, absent for other questions. */
  count?: number | null;
};
export type Recording = {
  title: string;
  camera_name: string;
  timezone: string;
  thumbnail_url: string | null;
};
export type Rejection = { message: string; retryable: boolean };
export type Step = "planning" | "searching" | "writing" | "looking_closer" | "correcting";
export type Outcome =
  | { type: "answer"; answer: Answer; recordings: Record<string, Recording> }
  | { type: "rejection"; rejection: Rejection }
  | { type: "error"; message: string }
  | { type: "stopped" };
export type Limits = {
  camera_ids: string[];
  t_start_abs: string | null;
  t_end_abs: string | null;
};
export type Turn = {
  id: string;
  question: string;
  step: Step | null;
  outcome: Outcome | null;
};

export const allClips = (answer: Answer) => [...answer.citations, ...answer.other_evidence];

export const stepLabels: Record<Step, string> = {
  planning: "Understanding the question",
  searching: "Searching the recordings",
  writing: "Reading the evidence",
  looking_closer: "Looking closer at some clips",
  correcting: "Checking the answer again",
};

export const investigationStatus = (signal?: AbortSignal) =>
  request<{ available: boolean; message: string | null }>("/api/queries/status", { signal });

/** Read newline-delimited events. Resolves with the final one, always sent by the server. */
export async function ask(
  question: string,
  limits: Limits,
  options: { signal: AbortSignal; onStep: (step: Step) => void },
): Promise<Outcome> {
  const response = await openStream("/api/queries", {
    method: "POST",
    body: JSON.stringify({ question, ...limits }),
    signal: options.signal,
  });
  const reader = response.body!.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  let outcome: Outcome | null = null;
  for (;;) {
    const { done, value } = await reader.read();
    buffer += value ?? "";
    const lines = buffer.split("\n");
    buffer = done ? "" : (lines.pop() ?? "");
    for (const line of lines) {
      if (!line.trim()) continue;
      const event = JSON.parse(line) as Outcome | { type: "progress"; step: Step };
      if (event.type === "progress") options.onStep(event.step);
      else outcome = event;
    }
    if (done) break;
  }
  if (!outcome) throw new Error("The answer was interrupted. Ask the question again.");
  return outcome;
}

/** Number citations in reading order, so the text, the list and the timeline agree. */
export function citationNumbers(answer: Answer): Map<string, number> {
  const ids = [...answer.text.matchAll(/\[(c\d+)\]/g)].map((match) => match[1]);
  return new Map([...new Set(ids)].map((id, index) => [id, index + 1]));
}

export function formatClock(value: string, timeZone: string, seconds = true) {
  return new Intl.DateTimeFormat("en-GB", {
    timeZone,
    hour: "2-digit",
    minute: "2-digit",
    second: seconds ? "2-digit" : undefined,
    hourCycle: "h23",
  }).format(new Date(value));
}
export function formatDay(value: string, timeZone: string) {
  return new Intl.DateTimeFormat(undefined, { timeZone, dateStyle: "medium" }).format(
    new Date(value),
  );
}
