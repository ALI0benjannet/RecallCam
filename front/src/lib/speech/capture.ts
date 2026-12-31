import { SAMPLE_RATE, StreamingResampler } from "./audio.ts";
import { UNSUPPORTED_SPEECH_MESSAGE } from "./errors.ts";

type AudioContextConstructor = typeof AudioContext;

const workletSource = `
class RecallCamCaptureProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    this.buffer = new Float32Array(2048);
    this.length = 0;
  }
  process(inputs) {
    const input = inputs[0];
    if (!input || !input.length) return true;
    const channels = input.length;
    const frames = input[0].length;
    for (let i = 0; i < frames; i += 1) {
      let sum = 0;
      for (let channel = 0; channel < channels; channel += 1) {
        sum += input[channel][i] || 0;
      }
      this.buffer[this.length] = sum / channels;
      this.length += 1;
      if (this.length === this.buffer.length) {
        this.port.postMessage(this.buffer, [this.buffer.buffer]);
        this.buffer = new Float32Array(2048);
        this.length = 0;
      }
    }
    return true;
  }
}
registerProcessor("recallcam-pcm-capture", RecallCamCaptureProcessor);
`;

function audioContextConstructor(): AudioContextConstructor | null {
  if (typeof window === "undefined") return null;
  const legacy = window as typeof window & { webkitAudioContext?: AudioContextConstructor };
  return window.AudioContext ?? legacy.webkitAudioContext ?? null;
}

export function speechSupported(): boolean {
  if (typeof window === "undefined" || typeof window.Worker === "undefined") return false;
  if (!window.isSecureContext || !navigator.mediaDevices?.getUserMedia) return false;
  return !!audioContextConstructor() && typeof window.AudioWorkletNode !== "undefined";
}

export async function getMicrophoneStream(): Promise<MediaStream> {
  if (!speechSupported() || !navigator.mediaDevices?.getUserMedia) {
    throw new Error(UNSUPPORTED_SPEECH_MESSAGE);
  }
  return navigator.mediaDevices.getUserMedia({
    audio: {
      channelCount: { ideal: 1 },
      echoCancellation: true,
      noiseSuppression: true,
      autoGainControl: true,
    },
    video: false,
  });
}

export type CaptureSession = { stop: () => void };

type CaptureOptions = {
  onPcm: (samples: Float32Array) => void;
  onError?: (error: unknown) => void;
};

/** Convert microphone audio to mono 16 kHz PCM and release every browser resource on stop. */
export async function startPcmCapture(
  stream: MediaStream,
  { onPcm, onError }: CaptureOptions,
): Promise<CaptureSession> {
  const Context = audioContextConstructor();
  if (!Context || typeof window.AudioWorkletNode === "undefined") {
    throw new Error(UNSUPPORTED_SPEECH_MESSAGE);
  }
  const context = new Context();
  let stopped = false;
  let moduleUrl = "";
  let source: MediaStreamAudioSourceNode | null = null;
  let processor: AudioWorkletNode | null = null;
  let mute: GainNode | null = null;

  const stop = () => {
    if (stopped) return;
    stopped = true;
    for (const track of stream.getTracks()) track.stop();
    if (processor) {
      processor.port.onmessage = null;
      processor.disconnect();
    }
    source?.disconnect();
    mute?.disconnect();
    if (moduleUrl) URL.revokeObjectURL(moduleUrl);
    if (context.state !== "closed") void context.close().catch(() => undefined);
  };

  try {
    await context.resume().catch(() => undefined);
    moduleUrl = URL.createObjectURL(new Blob([workletSource], { type: "application/javascript" }));
    await context.audioWorklet.addModule(moduleUrl);
    source = context.createMediaStreamSource(stream);
    processor = new AudioWorkletNode(context, "recallcam-pcm-capture", {
      numberOfInputs: 1,
      numberOfOutputs: 1,
      channelCount: 1,
      channelCountMode: "explicit",
    });
    mute = context.createGain();
    mute.gain.value = 0;
    const resampler = new StreamingResampler(context.sampleRate, SAMPLE_RATE);
    processor.port.onmessage = (event: MessageEvent<Float32Array>) => {
      if (stopped) return;
      try {
        const resampled = resampler.push(event.data);
        if (resampled.length) onPcm(resampled);
      } catch (error) {
        onError?.(error);
        stop();
      }
    };
    source.connect(processor);
    processor.connect(mute);
    mute.connect(context.destination);
    await context.resume().catch(() => undefined);
    return { stop };
  } catch (error) {
    stop();
    throw error;
  }
}
