import type {
  ModelProgress,
  ProgressMessage,
  SpeechDevice,
  SpeechLanguage,
  WorkerRequest,
  WorkerResponse,
} from "./protocol.ts";

export type LoadedModelInfo = { model: string; device: SpeechDevice };
export type ProgressListener = (
  progress: ModelProgress & { model: string; device: SpeechDevice },
) => void;

type Pending = {
  resolve: (value: LoadedModelInfo | string) => void;
  reject: (error: Error) => void;
  onProgress?: ProgressListener;
  onPartial?: (text: string) => void;
};

/** Main-thread adapter for the dedicated speech worker. It never sends audio anywhere else. */
export class SpeechWorkerClient {
  private worker: Worker | null = null;
  private nextId = 1;
  private readonly pending = new Map<number, Pending>();

  private ensureWorker(): Worker {
    if (this.worker) return this.worker;
    const worker = new Worker(new URL("./worker.ts", import.meta.url), {
      type: "module",
      name: "recallcam-speech",
    });
    worker.onmessage = (event: MessageEvent<WorkerResponse>) => this.receive(event.data);
    worker.onerror = () => {
      worker.terminate();
      if (this.worker === worker) this.worker = null;
      this.fail(new Error("Speech worker could not be started. Reload the page and try again."));
    };
    this.worker = worker;
    return worker;
  }

  load(onProgress?: ProgressListener): Promise<LoadedModelInfo> {
    const id = this.nextId++;
    const request: WorkerRequest = { type: "load", id };
    return new Promise<LoadedModelInfo>((resolve, reject) => {
      this.pending.set(id, {
        resolve: (value) => resolve(value as LoadedModelInfo),
        reject,
        onProgress,
      });
      this.ensureWorker().postMessage(request);
    });
  }

  transcribe(
    audio: Float32Array,
    overlap: boolean,
    language: SpeechLanguage,
    onProgress?: ProgressListener,
    onPartial?: (text: string) => void,
  ): Promise<string> {
    const id = this.nextId++;
    const request: WorkerRequest = { type: "transcribe", id, audio, overlap, language };
    return new Promise<string>((resolve, reject) => {
      this.pending.set(id, {
        resolve: (value) => resolve(value as string),
        reject,
        onProgress,
        onPartial,
      });
      const worker = this.ensureWorker();
      const transfer = [audio.buffer as ArrayBuffer];
      worker.postMessage(request, transfer);
    });
  }

  dispose() {
    this.worker?.terminate();
    this.worker = null;
    this.fail(new Error("Speech input was stopped."));
  }

  private receive(message: WorkerResponse) {
    const request = this.pending.get(message.id);
    if (!request) return;
    if (message.type === "progress") {
      const progress: ProgressMessage = message;
      request.onProgress?.(progress);
      return;
    }
    if (message.type === "partial") {
      request.onPartial?.(message.text);
      return;
    }
    this.pending.delete(message.id);
    if (message.type === "ready") {
      request.resolve({ model: message.model, device: message.device });
    } else if (message.type === "result") {
      request.resolve(message.text);
    } else {
      request.reject(new Error(message.message));
    }
  }

  private fail(error: Error) {
    const pending = [...this.pending.values()];
    this.pending.clear();
    for (const request of pending) request.reject(error);
  }
}
