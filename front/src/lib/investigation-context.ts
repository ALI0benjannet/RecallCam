import type { Limits } from "@/lib/investigation";
import { cameraTimeOffsets } from "@/lib/media";
import type { Camera } from "@/lib/types";

export type SearchContext = { camera: string; purpose: string; from: string; until: string };
export const emptySearchContext: SearchContext = {
  camera: "all",
  purpose: "",
  from: "",
  until: "",
};

export function contextTimezone(cameras: Camera[], camera: string) {
  const zones = new Set(
    cameras.filter((c) => camera === "all" || c.camera_id === camera).map((c) => c.timezone),
  );
  return zones.size === 1 ? [...zones][0] : null;
}

export class ContextIssue extends Error {
  constructor(
    message: string,
    public field: string,
  ) {
    super(message);
  }
}

/** Include both readings of a repeated clock hour; reject nonexistent local times. */
function instant(local: string, zone: string, edge: "start" | "end") {
  const values = cameraTimeOffsets(local, zone)
    .map((offset) => `${local}:00${offset}`)
    .sort((a, b) => Date.parse(a) - Date.parse(b));
  return (edge === "start" ? values[0] : values.at(-1)) ?? null;
}

export function questionContext(
  value: SearchContext,
  cameras: Camera[],
): { purpose: string; limits: Limits } {
  if (value.purpose.trim().length < 3)
    throw new ContextIssue("Give the reason for this search first.", "investigation-purpose");
  if (value.camera !== "all" && !cameras.some((c) => c.camera_id === value.camera))
    throw new ContextIssue("Choose an available camera or all cameras.", "investigation-camera");
  const limits: Limits = {
    camera_ids: value.camera === "all" ? [] : [value.camera],
    t_start_abs: null,
    t_end_abs: null,
  };
  if (value.from || value.until) {
    const zone = contextTimezone(cameras, value.camera);
    if (!zone)
      throw new ContextIssue(
        "Choose a camera with one timezone to set a period.",
        "investigation-camera",
      );
    if (!value.from || !value.until)
      throw new ContextIssue(
        "Give both the start and end of the period.",
        value.from ? "investigation-until" : "investigation-from",
      );
    limits.t_start_abs = instant(value.from, zone, "start");
    limits.t_end_abs = instant(value.until, zone, "end");
    if (!limits.t_start_abs || !limits.t_end_abs)
      throw new ContextIssue(
        "This time does not exist in the camera’s timezone. Choose another one.",
        "investigation-from",
      );
    if (Date.parse(limits.t_start_abs) >= Date.parse(limits.t_end_abs))
      throw new ContextIssue("The period end must be later than its start.", "investigation-until");
  }
  return { purpose: value.purpose.trim(), limits };
}
