export type SpeechModelSpec = {
  id: "onnx-community/whisper-base" | "Xenova/whisper-tiny";
  label: string;
};

export type SpeechDevice = "webgpu" | "wasm";

export type SpeechLanguage = "en" | "fr" | "ar";

export type ModelProgress = {
  phase: "loading" | "downloading";
  percent: number | null;
  file: string | null;
};

export type LoadRequest = { type: "load"; id: number };
export type TranscribeRequest = {
  type: "transcribe";
  id: number;
  audio: Float32Array;
  overlap: boolean;
  language: SpeechLanguage;
};

export type WorkerRequest = LoadRequest | TranscribeRequest;

export type ProgressMessage = {
  type: "progress";
  id: number;
  model: string;
  device: SpeechDevice;
  phase: ModelProgress["phase"];
  percent: number | null;
  file: string | null;
};

export type ReadyMessage = {
  type: "ready";
  id: number;
  model: string;
  device: SpeechDevice;
};

export type PartialMessage = { type: "partial"; id: number; text: string };

export type ResultMessage = { type: "result"; id: number; text: string };

export type ErrorMessage = { type: "error"; id: number; message: string };

export type WorkerResponse =
  ProgressMessage | ReadyMessage | PartialMessage | ResultMessage | ErrorMessage;
