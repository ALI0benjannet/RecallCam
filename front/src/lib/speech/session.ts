import { SAMPLE_RATE, hasSpeech } from "./audio.ts";
import { mergeTranscript } from "./transcript.ts";

export type SpeechTranscriberOptions = {
  transcribe: (
    pcm: Float32Array,
    overlap: boolean,
    onPartial?: (text: string) => void,
  ) => Promise<string>;
  onTranscript: (addition: string) => void;
  onPartial?: (addition: string) => void;
  onInferenceChange?: (active: boolean) => void;
  onError?: (error: unknown) => void;
  sampleRate?: number;
  chunkSeconds?: number;
  overlapSeconds?: number;
  minTailSeconds?: number;
  rmsThreshold?: number;
};

/**
 * Turns a continuous 16 kHz PCM stream into sequential, non-overlapping inference jobs.
 * Rolling chunks share a short audio overlap, whose repeated words are removed in the transcript.
 */
export class SpeechTranscriber {
  private readonly transcribe: SpeechTranscriberOptions["transcribe"];
  private readonly onTranscript: SpeechTranscriberOptions["onTranscript"];
  private readonly onPartial?: SpeechTranscriberOptions["onPartial"];
  private readonly onInferenceChange?: SpeechTranscriberOptions["onInferenceChange"];
  private readonly onError?: SpeechTranscriberOptions["onError"];
  private readonly chunkSamples: number;
  private readonly overlapSamples: number;
  private readonly minTailSamples: number;
  private readonly rmsThreshold: number;

  private buffer = new Float32Array(0);
  private overlapInBuffer = 0;
  private accepting = true;
  private finishing = false;
  private cancelled = false;
  private failed = false;
  private inFlight = false;
  private transcript = "";
  private finishPromise: Promise<void> | null = null;
  private resolveFinish: (() => void) | null = null;

  constructor(options: SpeechTranscriberOptions) {
    const sampleRate = options.sampleRate ?? SAMPLE_RATE;
    const chunkSeconds = options.chunkSeconds ?? 4;
    const overlapSeconds = options.overlapSeconds ?? 1;
    if (!(chunkSeconds > overlapSeconds && overlapSeconds >= 0)) {
      throw new Error("Chunk length must exceed the overlap.");
    }
    this.transcribe = options.transcribe;
    this.onTranscript = options.onTranscript;
    this.onPartial = options.onPartial;
    this.onInferenceChange = options.onInferenceChange;
    this.onError = options.onError;
    this.chunkSamples = Math.round(chunkSeconds * sampleRate);
    this.overlapSamples = Math.round(overlapSeconds * sampleRate);
    this.minTailSamples = Math.round((options.minTailSeconds ?? 0.3) * sampleRate);
    this.rmsThreshold = options.rmsThreshold ?? 0.01;
  }

  get busy() {
    return this.inFlight;
  }

  push(samples: Float32Array) {
    if (!this.accepting || this.cancelled || this.failed || !samples.length) return;
    const combined = new Float32Array(this.buffer.length + samples.length);
    combined.set(this.buffer);
    combined.set(samples, this.buffer.length);
    this.buffer = combined;
    this.pump();
  }

  finish(): Promise<void> {
    if (this.cancelled || this.failed) return Promise.resolve();
    if (this.finishPromise) return this.finishPromise;
    this.accepting = false;
    this.finishing = true;
    this.finishPromise = new Promise((resolve) => {
      this.resolveFinish = resolve;
    });
    this.pump();
    this.settle();
    return this.finishPromise;
  }

  cancel() {
    this.cancelled = true;
    this.accepting = false;
    this.finishing = false;
    this.buffer = new Float32Array(0);
    this.overlapInBuffer = 0;
    this.onPartial?.("");
    this.settle();
  }

  private pump() {
    if (this.cancelled || this.failed || this.inFlight) {
      this.settle();
      return;
    }
    let chunk: Float32Array | null = null;
    let overlap = false;
    if (this.buffer.length >= this.chunkSamples) {
      chunk = this.buffer.slice(0, this.chunkSamples);
      overlap = this.overlapInBuffer > 0;
      this.buffer = this.buffer.slice(this.chunkSamples - this.overlapSamples);
      this.overlapInBuffer = this.overlapSamples;
    } else if (this.finishing && this.buffer.length - this.overlapInBuffer > this.minTailSamples) {
      chunk = this.buffer;
      overlap = this.overlapInBuffer > 0;
      this.buffer = new Float32Array(0);
      this.overlapInBuffer = 0;
    }
    if (!chunk) {
      this.settle();
      return;
    }
    if (!hasSpeech(chunk, this.rmsThreshold)) {
      this.pump();
      return;
    }
    const audio = chunk;
    const onPartial = (text: string) => {
      if (this.cancelled || this.failed) return;
      const preview = mergeTranscript(this.transcript, text ?? "", overlap);
      this.onPartial?.(preview.addition);
    };
    this.inFlight = true;
    this.onInferenceChange?.(true);
    Promise.resolve()
      .then(() => this.transcribe(audio, overlap, onPartial))
      .then((text) => {
        if (this.cancelled) return;
        this.onPartial?.("");
        const merged = mergeTranscript(this.transcript, text ?? "", overlap);
        this.transcript = merged.text;
        if (merged.addition) this.onTranscript(merged.addition);
      })
      .catch((error: unknown) => {
        if (this.cancelled) return;
        this.onPartial?.("");
        this.failed = true;
        this.accepting = false;
        this.buffer = new Float32Array(0);
        this.overlapInBuffer = 0;
        this.onError?.(error);
      })
      .finally(() => {
        this.inFlight = false;
        if (!this.cancelled) {
          this.onInferenceChange?.(false);
          this.pump();
        }
      });
  }

  private settle() {
    if (!this.finishing || this.inFlight) return;
    if (!this.cancelled && !this.failed) {
      const remaining = this.buffer.length - this.overlapInBuffer;
      if (remaining > this.minTailSamples) return;
    }
    this.finishing = false;
    const resolve = this.resolveFinish;
    this.resolveFinish = null;
    resolve?.();
  }
}
