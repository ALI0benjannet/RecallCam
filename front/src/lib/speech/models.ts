import type { SpeechDevice, SpeechLanguage, SpeechModelSpec } from "./protocol.ts";

export const SPEECH_MODELS: readonly SpeechModelSpec[] = [
  { id: "onnx-community/whisper-base", label: "Whisper Base" },
  { id: "Xenova/whisper-tiny", label: "Whisper Tiny" },
];

export const SPEECH_LANGUAGES: readonly {
  id: SpeechLanguage;
  label: string;
  short: string;
}[] = [
  { id: "en", label: "English", short: "EN" },
  { id: "fr", label: "Français", short: "FR" },
  { id: "ar", label: "العربية", short: "AR" },
];

export type ModelCandidate = { model: SpeechModelSpec; device: SpeechDevice };

/** Prefer the full multilingual model on WebGPU, then WASM, then the lightweight fallback. */
export function modelCandidates(webGpuAvailable: boolean): ModelCandidate[] {
  const [base, tiny] = SPEECH_MODELS;
  const wasm: ModelCandidate[] = [
    { model: base, device: "wasm" },
    { model: tiny, device: "wasm" },
  ];
  return webGpuAvailable ? [{ model: base, device: "webgpu" }, ...wasm] : wasm;
}

/** Every supported model has q4 (WebGPU) and q8/quantized (WASM) ONNX weights. */
export function modelDtype(device: SpeechDevice): Record<string, "q4" | "q8"> {
  const dtype = device === "webgpu" ? "q4" : "q8";
  return { encoder_model: dtype, decoder_model_merged: dtype };
}
