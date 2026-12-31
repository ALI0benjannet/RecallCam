export const SAMPLE_RATE = 16_000;

/** Streaming linear-interpolation resampler that preserves phase across audio callbacks. */
export class StreamingResampler {
  readonly inputRate: number;
  readonly outputRate: number;
  private readonly step: number;
  private pending = new Float32Array(0);
  private position = 0;

  constructor(inputRate: number, outputRate = SAMPLE_RATE) {
    if (!(inputRate > 0) || !(outputRate > 0)) throw new Error("Sample rates must be positive.");
    this.inputRate = inputRate;
    this.outputRate = outputRate;
    this.step = inputRate / outputRate;
  }

  push(input: Float32Array): Float32Array {
    if (!input.length) return new Float32Array(0);
    const combined = new Float32Array(this.pending.length + input.length);
    combined.set(this.pending);
    combined.set(input, this.pending.length);
    const output: number[] = [];
    // Keep one look-ahead sample for interpolation across callback boundaries.
    while (this.position < combined.length - 1) {
      const index = Math.floor(this.position);
      const fraction = this.position - index;
      const first = combined[index];
      const second = combined[index + 1];
      output.push(first + (second - first) * fraction);
      this.position += this.step;
    }
    const consumed = Math.min(Math.floor(this.position), combined.length);
    this.pending = combined.slice(consumed);
    this.position -= consumed;
    return Float32Array.from(output);
  }
}

/** Resample a complete mono PCM buffer to the requested rate. */
export function resamplePcm(
  input: Float32Array,
  inputRate: number,
  outputRate = SAMPLE_RATE,
): Float32Array {
  if (!(inputRate > 0) || !(outputRate > 0)) throw new Error("Sample rates must be positive.");
  if (!input.length) return new Float32Array(0);
  if (inputRate === outputRate) return input.slice();
  const step = inputRate / outputRate;
  const length = Math.max(1, Math.round((input.length * outputRate) / inputRate));
  const output = new Float32Array(length);
  for (let i = 0; i < length; i += 1) {
    const position = Math.min(i * step, input.length - 1);
    const index = Math.floor(position);
    const fraction = position - index;
    const next = Math.min(index + 1, input.length - 1);
    output[i] = input[index] + (input[next] - input[index]) * fraction;
  }
  return output;
}

/** Energy-based gate: silent chunks never reach the speech model. */
export function hasSpeech(samples: Float32Array, rmsThreshold = 0.01): boolean {
  if (!samples.length) return false;
  let sum = 0;
  for (let i = 0; i < samples.length; i += 1) sum += samples[i] * samples[i];
  return Math.sqrt(sum / samples.length) >= rmsThreshold;
}
