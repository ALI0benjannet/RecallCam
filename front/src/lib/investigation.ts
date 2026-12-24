import { download, openStream, request } from "./api-client";
import type { Page } from "./types";
import type { SearchContext } from "./investigation-context";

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
  | { type: "error"; code?: string; message: string }
  | { type: "stopped"; message?: string };
export type Language = "en" | "fr" | "ar";
export type ToolKey = "search" | "events" | "tracks" | "summary" | "moment" | "inspect" | "other";
export type ToolState = "running" | "completed" | "failed" | "cancelled";
/** One tool card (stream 1.0). Completed means the call finished; `found` may be 0. */
export type ToolCard = {
  call_id: string;
  tool: ToolKey;
  state: ToolState;
  found: number | null;
};

/** Tool cards speak the question's language; the rest of the page stays in English. */
export const toolText: Record<
  Language,
  {
    labels: Record<ToolKey, string>;
    states: Record<ToolState, string>;
    found: (n: number) => string;
  }
> = {
  en: {
    labels: {
      search: "Searching recordings",
      events: "Checking events",
      tracks: "Following people and vehicles",
      summary: "Reading summaries",
      moment: "Locating the moment",
      inspect: "Inspecting a clip",
      other: "Looking up",
    },
    states: { running: "in progress", completed: "done", failed: "failed", cancelled: "stopped" },
    found: (n) => (n ? `${n} ${n === 1 ? "clip" : "clips"}` : "no match"),
  },
  fr: {
    labels: {
      search: "Recherche dans les enregistrements",
      events: "Vérification des événements",
      tracks: "Suivi des personnes et des véhicules",
      summary: "Lecture des résumés",
      moment: "Localisation du moment",
      inspect: "Examen d'un extrait",
      other: "Recherche",
    },
    states: { running: "en cours", completed: "terminé", failed: "échec", cancelled: "arrêté" },
    found: (n) => (n ? `${n} ${n === 1 ? "extrait" : "extraits"}` : "aucun résultat"),
  },
  ar: {
    labels: {
      search: "البحث في التسجيلات",
      events: "التحقق من الأحداث",
      tracks: "تتبع الأشخاص والمركبات",
      summary: "قراءة الملخصات",
      moment: "تحديد اللحظة",
      inspect: "فحص مقطع",
      other: "بحث",
    },
    states: { running: "جارٍ", completed: "تم", failed: "فشل", cancelled: "توقف" },
    found: (n) =>
      n === 0
        ? "لا نتائج"
        : n === 1
          ? "مقطع واحد"
          : n === 2
            ? "مقطعان"
            : n <= 10
              ? `${n} مقاطع`
              : `${n} مقطعًا`,
  },
};
/** Checked answer text received so far, for one answer version. */
export type Draft = { version: number; text: string };
export type Limits = {
  camera_ids: string[];
  t_start_abs: string | null;
  t_end_abs: string | null;
};
export type Verdict = "correct" | "wrong";
/** By target: "answer" or a clip ID. */
export type Verdicts = Record<string, Verdict>;
export type QuestionSummary = {
  query_id: string;
  asked_at: string;
  user_name: string;
  purpose: string;
  question: string;
  status: keyof typeof statusLabels;
  clip_count: number;
  evidence_removed: boolean;
};
export type ToolCall = {
  name: string;
  arguments: string;
  outcome: string;
  evidence_ids: string[];
  count: number | null;
  latency_ms: number;
};
export type QuestionDetail = QuestionSummary & {
  outcome: Outcome | null;
  feedback: Verdicts;
  /** Only with audit:read. */
  tool_calls: ToolCall[] | null;
};
export type ActivityEntry =
  | { id: string; kind: "progress"; step: Step }
  | { id: string; kind: "tool"; card: ToolCard }
  | { id: string; kind: "reset" };
export type Turn = {
  id: string;
  question: string;
  step: Step | null;
  outcome: Outcome | null;
  tools?: ToolCard[];
  /** Public stream events only; no private model reasoning or tool arguments. */
  activity?: ActivityEntry[];
  /** In-memory controls used for this message, so retry does not silently change scope. */
  context?: SearchContext;
  /** The question's language, sent once the question is understood. */
  language?: Language | null;
  draft?: Draft | null;
};

export const allClips = (answer: Answer) => [...answer.citations, ...answer.other_evidence];

export const statusLabels = {
  RUNNING: "Unfinished",
  ANSWERED: "Answered",
  NOT_FOUND: "No evidence found",
  EVIDENCE_ONLY: "Clips only",
  FAILED: "Failed",
  REJECTED: "Refused",
  ERROR: "Error",
  CANCELLED: "Stopped",
};

type ServerOutcome = Outcome | { type: "cancelled"; message: string };
/** The server says "cancelled"; the page calls it "stopped", as when the user stops it. */
export const toOutcome = (outcome: ServerOutcome): Outcome =>
  outcome.type === "cancelled" ? { type: "stopped", message: outcome.message } : outcome;

export const questions = (params: URLSearchParams) =>
  request<Page<QuestionSummary>>(`/api/queries?${params}`);
export const storedQuestion = (id: string) =>
  request<QuestionDetail>(`/api/queries/${id}`).then((detail) => ({
    ...detail,
    outcome: detail.outcome && toOutcome(detail.outcome as ServerOutcome),
  }));
export const sendVerdict = (id: string, target: string, verdict: Verdict | null) =>
  request<void>(`/api/queries/${id}/feedback`, {
    method: "PUT",
    body: JSON.stringify({ target, verdict }),
  });
export const exportEvidence = (id: string) =>
  download(
    `/api/queries/${id}/export`,
    { method: "POST", body: "{}" },
    `evidence-${id.slice(0, 8)}.zip`,
  );

export const stepLabels: Record<Step, string> = {
  planning: "Understanding the question",
  searching: "Searching the recordings",
  writing: "Preparing the response",
  looking_closer: "Looking closer at some clips",
  correcting: "Checking the answer again",
};

export const investigationStatus = (signal?: AbortSignal) =>
  request<{ available: boolean; message: string | null }>("/api/queries/status", { signal });

type StreamEvent = { query_id: string; seq: number } & (
  | { type: "progress"; step: Step; language: Language | null }
  | ({ type: "tool" } & ToolCard)
  | { type: "text"; version: number; delta: string; citations: string[] }
  | { type: "reset"; version: number }
  | ServerOutcome
);

/**
 * Read newline-delimited events (stream 0.1). Resolves with the final one, always sent by
 * the server. Text is already checked by the server; a reset withdraws earlier versions.
 */
export async function ask(
  question: string,
  purpose: string,
  limits: Limits,
  options: {
    signal: AbortSignal;
    onStep: (step: Step, language: Language | null) => void;
    onTool?: (card: ToolCard) => void;
    onText?: (version: number, delta: string) => void;
    onReset?: (version: number) => void;
  },
): Promise<Outcome> {
  const response = await openStream("/api/queries", {
    method: "POST",
    body: JSON.stringify({ question, purpose, ...limits }),
    signal: options.signal,
  });
  const reader = response.body!.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  let outcome: Outcome | null = null;
  let queryId: string | null = null;
  let last = -1;
  for (;;) {
    const { done, value } = await reader.read();
    buffer += value ?? "";
    const lines = buffer.split("\n");
    buffer = done ? "" : (lines.pop() ?? "");
    for (const line of lines) {
      if (!line.trim()) continue;
      const event = JSON.parse(line) as StreamEvent;
      // One stream is one question: ignore repeated, late or foreign lines.
      queryId ??= event.query_id;
      if (event.query_id !== queryId || event.seq <= last || outcome) continue;
      last = event.seq;
      if (event.type === "progress") options.onStep(event.step, event.language ?? null);
      else if (event.type === "tool") {
        const { call_id, tool, state, found } = event;
        options.onTool?.({ call_id, tool, state, found: found ?? null });
      } else if (event.type === "text") options.onText?.(event.version, event.delta);
      else if (event.type === "reset") options.onReset?.(event.version);
      else outcome = toOutcome(event);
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
