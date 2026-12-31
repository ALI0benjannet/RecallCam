import { env, pipeline, WhisperTextStreamer, type ProgressInfo } from "@huggingface/transformers";
import { modelCandidates, modelDtype, type ModelCandidate } from "./models.ts";
import type { SpeechDevice, SpeechLanguage, WorkerRequest, WorkerResponse } from "./protocol.ts";

type SpeechPipeline = {
  (
    audio: Float32Array,
    options?: Record<string, unknown>,
  ): Promise<{ text?: string } | { text?: string }[]>;
  dispose?: () => Promise<void> | void;
};

type WhisperTokenizer = ConstructorParameters<typeof WhisperTextStreamer>[0];

type LoadedPipeline = {
  pipeline: SpeechPipeline;
  tokenizer: WhisperTokenizer | null;
  model: string;
  device: SpeechDevice;
  candidateIndex: number;
};

type WorkerScope = {
  onmessage: ((event: MessageEvent<WorkerRequest>) => void) | null;
  postMessage: (message: WorkerResponse) => void;
};

const scope = self as unknown as WorkerScope;

env.allowLocalModels = false;
env.useBrowserCache = true;

let candidates: Promise<ModelCandidate[]> | null = null;
let candidateIndex = 0;
let loaded: LoadedPipeline | null = null;
let loadPromise: Promise<LoadedPipeline> | null = null;
let progressRequestId = 0;

async function detectWebGpu(): Promise<boolean> {
  const gpu = (
    navigator as Navigator & {
      gpu?: { requestAdapter?: () => Promise<unknown> };
    }
  ).gpu;
  if (!gpu?.requestAdapter) return false;
  try {
    return !!(await gpu.requestAdapter());
  } catch {
    return false;
  }
}

function getCandidates(): Promise<ModelCandidate[]> {
  if (!candidates) candidates = detectWebGpu().then(modelCandidates);
  return candidates;
}

function postProgress(
  requestId: number,
  candidate: ModelCandidate,
  phase: "loading" | "downloading",
  percent: number | null,
  file: string | null,
) {
  scope.postMessage({
    type: "progress",
    id: requestId,
    model: candidate.model.id,
    device: candidate.device,
    phase,
    percent,
    file,
  });
}

async function ensurePipeline(requestId: number): Promise<LoadedPipeline> {
  if (loaded) return loaded;
  if (!loadPromise) {
    progressRequestId = requestId;
    const attempt = (async () => {
      const options = await getCandidates();
      while (candidateIndex < options.length) {
        const candidate = options[candidateIndex];
        const activeIndex = candidateIndex;
        let lastPercent = -1;
        let lastPhase = "";
        postProgress(progressRequestId, candidate, "loading", null, null);
        try {
          const progressCallback = (info: ProgressInfo) => {
            if (info.status !== "progress_total") return;
            const percent = Math.max(0, Math.min(100, Math.round(info.progress)));
            const phase = info.progress > 0 && info.progress < 100 ? "downloading" : "loading";
            if (phase === lastPhase && Math.abs(percent - lastPercent) < 1) return;
            lastPhase = phase;
            lastPercent = percent;
            postProgress(progressRequestId, candidate, phase, percent, null);
          };
          const instance = (await pipeline("automatic-speech-recognition", candidate.model.id, {
            device: candidate.device,
            dtype: modelDtype(candidate.device),
            progress_callback: progressCallback,
          })) as unknown as SpeechPipeline;
          const result: LoadedPipeline = {
            pipeline: instance,
            tokenizer: (instance as unknown as { tokenizer?: WhisperTokenizer }).tokenizer ?? null,
            model: candidate.model.id,
            device: candidate.device,
            candidateIndex: activeIndex,
          };
          loaded = result;
          return result;
        } catch {
          candidateIndex += 1;
        }
      }
      candidateIndex = 0;
      throw new Error("Speech model could not be loaded. Check your connection and try again.");
    })();
    loadPromise = attempt.finally(() => {
      loadPromise = null;
    });
  }
  return loadPromise;
}

async function releaseLoaded(active: LoadedPipeline) {
  loaded = null;
  try {
    await active.pipeline.dispose?.();
  } catch {
    // The worker or GPU context may already be gone; the next fallback still proceeds.
  }
}

function outputText(output: { text?: string } | { text?: string }[]): string {
  if (Array.isArray(output))
    return output
      .map((part) => part.text ?? "")
      .join(" ")
      .trim();
  return (output.text ?? "").trim();
}

async function transcribeWithFallback(
  requestId: number,
  audio: Float32Array,
  language: SpeechLanguage,
): Promise<string> {
  const options = await getCandidates();
  for (let attempt = 0; attempt <= options.length; attempt += 1) {
    const active = await ensurePipeline(requestId);
    try {
      let streamed = "";
      const streamer = active.tokenizer
        ? new WhisperTextStreamer(active.tokenizer, {
            skip_prompt: true,
            skip_special_tokens: true,
            callback_function: (piece) => {
              if (!piece) return;
              streamed += piece;
              const text = streamed.replace(/^\s+/, "");
              if (text) scope.postMessage({ type: "partial", id: requestId, text });
            },
          })
        : null;
      const output = await active.pipeline(audio, {
        task: "transcribe",
        language,
        return_timestamps: false,
        ...(streamer ? { streamer } : {}),
      });
      return outputText(output);
    } catch {
      scope.postMessage({ type: "partial", id: requestId, text: "" });
      await releaseLoaded(active);
      candidateIndex = active.candidateIndex + 1;
      if (candidateIndex >= options.length) {
        candidateIndex = 0;
        throw new Error("Speech transcription failed. Try again.");
      }
    }
  }
  candidateIndex = 0;
  throw new Error("Speech transcription failed. Try again.");
}

scope.onmessage = (event: MessageEvent<WorkerRequest>) => {
  const request = event.data;
  if (!request || typeof request !== "object") return;
  if (request.type === "load") {
    void ensurePipeline(request.id)
      .then((active) => {
        scope.postMessage({
          type: "ready",
          id: request.id,
          model: active.model,
          device: active.device,
        });
      })
      .catch((error: unknown) => {
        scope.postMessage({
          type: "error",
          id: request.id,
          message: error instanceof Error ? error.message : "Speech model could not be loaded.",
        });
      });
    return;
  }
  if (request.type === "transcribe") {
    void transcribeWithFallback(request.id, request.audio, request.language)
      .then((text) => {
        scope.postMessage({ type: "result", id: request.id, text });
      })
      .catch((error: unknown) => {
        scope.postMessage({
          type: "error",
          id: request.id,
          message: error instanceof Error ? error.message : "Speech transcription failed.",
        });
      });
  }
};
