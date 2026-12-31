"use client";

import { useEffect, useRef, useState } from "react";
import {
  getMicrophoneStream,
  speechSupported,
  startPcmCapture,
  type CaptureSession,
} from "./capture.ts";
import { SpeechWorkerClient, type LoadedModelInfo } from "./client.ts";
import { speechErrorMessage, UNSUPPORTED_SPEECH_MESSAGE } from "./errors.ts";
import type { SpeechLanguage } from "./protocol.ts";
import { SpeechTranscriber } from "./session.ts";

export type SpeechPhase =
  "idle" | "requesting" | "loading" | "downloading" | "recording" | "transcribing" | "error";

type Session = {
  cancelled: boolean;
  stage: "starting" | "recording" | "finishing";
  loadingModel: boolean;
  stream: MediaStream | null;
  capture: CaptureSession | null;
  transcriber: SpeechTranscriber | null;
};

type SpeechOptions = {
  onTranscript: (text: string) => void;
  disabled?: boolean;
  language?: SpeechLanguage;
};

export type SpeechController = {
  phase: SpeechPhase;
  message: string | null;
  progress: number | null;
  model: LoadedModelInfo | null;
  preview: string;
  transcribing: boolean;
  busy: boolean;
  start: () => void;
  stop: () => void;
  toggle: () => void;
};

function stopTracks(stream: MediaStream | null) {
  if (!stream) return;
  for (const track of stream.getTracks()) track.stop();
}

export function useSpeechToText({
  onTranscript,
  disabled = false,
  language = "en",
}: SpeechOptions): SpeechController {
  const options = useRef({ onTranscript, disabled, language });
  options.current = { onTranscript, disabled, language };
  const [phase, setPhase] = useState<SpeechPhase>("idle");
  const [message, setMessage] = useState<string | null>(null);
  const [progress, setProgress] = useState<number | null>(null);
  const [model, setModel] = useState<LoadedModelInfo | null>(null);
  const [preview, setPreview] = useState("");
  const [transcribing, setTranscribing] = useState(false);
  const sessionRef = useRef<Session | null>(null);
  const clientRef = useRef<SpeechWorkerClient | null>(null);
  const mountedRef = useRef(true);

  function releaseCapture(session: Session) {
    if (session.capture) {
      session.capture.stop();
      session.capture = null;
    }
    stopTracks(session.stream);
    session.stream = null;
  }

  function resetClient() {
    clientRef.current?.dispose();
    clientRef.current = null;
  }

  function failSession(session: Session, error: unknown) {
    if (session.cancelled) return;
    const modelStarted = session.loadingModel || !!session.transcriber;
    session.cancelled = true;
    session.transcriber?.cancel();
    releaseCapture(session);
    if (sessionRef.current === session) sessionRef.current = null;
    if (modelStarted) resetClient();
    if (!mountedRef.current) return;
    setPreview("");
    setTranscribing(false);
    setProgress(null);
    setMessage(speechErrorMessage(error));
    setPhase("error");
  }

  function cancelSession(session: Session, abortModelLoad: boolean) {
    session.cancelled = true;
    session.stage = "finishing";
    session.transcriber?.cancel();
    releaseCapture(session);
    if (abortModelLoad) resetClient();
    if (sessionRef.current === session) sessionRef.current = null;
    if (!mountedRef.current) return;
    setPreview("");
    setTranscribing(false);
    setProgress(null);
    setMessage(null);
    setPhase("idle");
  }

  function start() {
    if (options.current.disabled || sessionRef.current) return;
    if (!speechSupported()) {
      setPreview("");
      setTranscribing(false);
      setProgress(null);
      setMessage(UNSUPPORTED_SPEECH_MESSAGE);
      setPhase("error");
      return;
    }
    const session: Session = {
      cancelled: false,
      stage: "starting",
      loadingModel: false,
      stream: null,
      capture: null,
      transcriber: null,
    };
    sessionRef.current = session;
    const sessionLanguage = options.current.language;
    setMessage(null);
    setProgress(null);
    setPreview("");
    setTranscribing(false);
    setPhase("requesting");

    void (async () => {
      try {
        const stream = await getMicrophoneStream();
        if (session.cancelled || sessionRef.current !== session) {
          stopTracks(stream);
          return;
        }
        session.stream = stream;
        setPhase("loading");
        const client = clientRef.current ?? (clientRef.current = new SpeechWorkerClient());
        session.loadingModel = true;
        const info = await client.load((update) => {
          if (session.cancelled || sessionRef.current !== session) return;
          if (update.phase === "downloading" && update.percent !== null) {
            setPhase("downloading");
            setProgress(Math.round(update.percent));
          } else {
            setPhase("loading");
            setProgress(null);
          }
        });
        session.loadingModel = false;
        if (session.cancelled || sessionRef.current !== session) {
          stopTracks(session.stream);
          session.stream = null;
          return;
        }
        setModel(info);
        const transcriber = new SpeechTranscriber({
          transcribe: (audio, overlap, onPartial) =>
            client.transcribe(
              audio,
              overlap,
              sessionLanguage,
              (update) => {
                if (session.cancelled || sessionRef.current !== session) return;
                setModel({ model: update.model, device: update.device });
                if (update.phase === "downloading" && update.percent !== null) {
                  setMessage(`Downloading fallback speech model ${Math.round(update.percent)}%`);
                } else {
                  setMessage(null);
                }
              },
              (text) => {
                if (!session.cancelled && sessionRef.current === session) onPartial?.(text);
              },
            ),
          onTranscript: (text) => {
            if (!session.cancelled && sessionRef.current === session) {
              options.current.onTranscript(text);
            }
          },
          onPartial: (text) => {
            if (!session.cancelled && sessionRef.current === session) setPreview(text);
          },
          onInferenceChange: (active) => {
            if (!session.cancelled && sessionRef.current === session) setTranscribing(active);
          },
          onError: (error) => {
            if (!session.cancelled && sessionRef.current === session) failSession(session, error);
          },
        });
        session.transcriber = transcriber;
        if (!session.stream) {
          transcriber.cancel();
          return;
        }
        const capture = await startPcmCapture(session.stream, {
          onPcm: (pcm) => {
            if (!session.cancelled && sessionRef.current === session) transcriber.push(pcm);
          },
          onError: (error) => {
            if (!session.cancelled && sessionRef.current === session) failSession(session, error);
          },
        });
        if (session.cancelled || sessionRef.current !== session) {
          capture.stop();
          return;
        }
        session.capture = capture;
        session.stage = "recording";
        setProgress(null);
        setPhase("recording");
      } catch (error) {
        if (session.cancelled || sessionRef.current !== session) return;
        session.loadingModel = false;
        failSession(session, error);
      }
    })();
  }

  function stop() {
    const session = sessionRef.current;
    if (!session) return;
    if (session.stage === "starting") {
      cancelSession(session, session.loadingModel);
      return;
    }
    if (session.stage === "recording") {
      session.stage = "finishing";
      releaseCapture(session);
      const transcriber = session.transcriber;
      setPhase("transcribing");
      setTranscribing(!!transcriber?.busy);
      if (!transcriber) {
        sessionRef.current = null;
        setPreview("");
        setTranscribing(false);
        setPhase("idle");
        return;
      }
      void transcriber.finish().then(() => {
        if (sessionRef.current !== session || session.cancelled) return;
        sessionRef.current = null;
        if (!mountedRef.current) return;
        setPreview("");
        setTranscribing(false);
        setProgress(null);
        setPhase("idle");
      });
    }
  }

  function toggle() {
    if (phase === "idle" || phase === "error") start();
    else if (
      phase === "requesting" ||
      phase === "loading" ||
      phase === "downloading" ||
      phase === "recording"
    ) {
      stop();
    }
  }

  useEffect(() => {
    if (!disabled) return;
    const session = sessionRef.current;
    if (session) cancelSession(session, session.loadingModel);
    else {
      setPreview("");
      setMessage(null);
      setPhase("idle");
    }
  }, [disabled]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      const session = sessionRef.current;
      if (session) {
        session.cancelled = true;
        session.transcriber?.cancel();
        releaseCapture(session);
        sessionRef.current = null;
      }
      resetClient();
    };
  }, []);

  const busy =
    phase === "requesting" ||
    phase === "loading" ||
    phase === "downloading" ||
    phase === "recording" ||
    phase === "transcribing";

  return {
    phase,
    message,
    progress,
    model,
    preview,
    transcribing,
    busy,
    start,
    stop,
    toggle,
  };
}
