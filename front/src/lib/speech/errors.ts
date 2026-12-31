export const UNSUPPORTED_SPEECH_MESSAGE =
  "Speech input isn't supported in this browser. Try a recent Chrome, Edge, Safari or Firefox over HTTPS.";

export function speechErrorMessage(error: unknown): string {
  if (typeof window !== "undefined") {
    if (!window.isSecureContext)
      return "Speech input needs a secure connection (HTTPS or localhost).";
    if (!navigator.mediaDevices?.getUserMedia) return UNSUPPORTED_SPEECH_MESSAGE;
  }
  const name = error && typeof error === "object" && "name" in error ? String(error.name) : "";
  if (name === "NotAllowedError" || name === "PermissionDeniedError" || name === "SecurityError") {
    return "Microphone permission was denied. Allow microphone access in your browser and try again.";
  }
  if (name === "NotFoundError" || name === "DevicesNotFoundError") {
    return "No microphone was found on this device.";
  }
  if (name === "NotReadableError" || name === "TrackStartError") {
    return "The microphone is unavailable or in use by another application.";
  }
  if (name === "OverconstrainedError") {
    return "This microphone does not support the required audio capture settings.";
  }
  if (name === "AbortError") return "Microphone access was interrupted. Try again.";
  if (error instanceof Error && error.message) return error.message;
  return "Speech input could not be started. Try again.";
}
