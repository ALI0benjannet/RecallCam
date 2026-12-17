// Mirrors shared/src/recallcam_shared/contracts/camera_configuration.py for inline feedback.
// The backend validation remains authoritative.
import type { CameraGeometry, CameraLine, CameraZone, NormalizedPoint } from "./types";

export const MAX_LINES = 20;
export const MAX_ZONES = 20;
export const MAX_ZONE_POINTS = 32;
export const MIN_LINE_LENGTH = 0.02;
export const MIN_ZONE_AREA = 0.0005;

export const clamp01 = (value: number) => Math.min(1, Math.max(0, value));
// Keep stored coordinates short and stable across saves.
export const roundPoint = (point: NormalizedPoint): NormalizedPoint => ({
  x: Math.round(clamp01(point.x) * 10000) / 10000,
  y: Math.round(clamp01(point.y) * 10000) / 10000,
});

function cross(origin: NormalizedPoint, a: NormalizedPoint, b: NormalizedPoint) {
  return (a.x - origin.x) * (b.y - origin.y) - (a.y - origin.y) * (b.x - origin.x);
}

/** Same convention as the backend: y grows downward, so a positive cross product is on the right. */
export function lineSide(
  start: NormalizedPoint,
  end: NormalizedPoint,
  point: NormalizedPoint,
): "negative" | "positive" | null {
  const value = cross(start, end, point);
  if (Math.abs(value) < 1e-12) return null;
  return value > 0 ? "positive" : "negative";
}

function segmentsIntersect(
  a: NormalizedPoint,
  b: NormalizedPoint,
  c: NormalizedPoint,
  d: NormalizedPoint,
) {
  return cross(c, d, a) * cross(c, d, b) < 0 && cross(a, b, c) * cross(a, b, d) < 0;
}

export function polygonArea(points: NormalizedPoint[]) {
  let total = 0;
  points.forEach((point, index) => {
    const next = points[(index + 1) % points.length];
    total += point.x * next.y - next.x * point.y;
  });
  return Math.abs(total) / 2;
}

export function lineLength(line: Pick<CameraLine, "start" | "end">) {
  return Math.hypot(line.end.x - line.start.x, line.end.y - line.start.y);
}

export function zoneProblem(points: NormalizedPoint[]): string | null {
  if (points.length < 3) return "needs at least 3 points";
  if (points.length > MAX_ZONE_POINTS) return `can have at most ${MAX_ZONE_POINTS} points`;
  const count = points.length;
  for (let i = 0; i < count; i++) {
    for (let j = i + 1; j < count; j++) {
      if (j === i + 1 || (i === 0 && j === count - 1)) continue;
      if (segmentsIntersect(points[i], points[(i + 1) % count], points[j], points[(j + 1) % count]))
        return "has edges that cross each other";
    }
  }
  if (polygonArea(points) < MIN_ZONE_AREA) return "is too small or its points are aligned";
  return null;
}

/** Human-readable problems that would make the backend reject the geometry. */
export function geometryProblems(geometry: CameraGeometry): string[] {
  const problems: string[] = [];
  const names = new Map<string, number>();
  const label = (kind: string, name: string) => (name.trim() ? `${kind} “${name.trim()}”` : kind);
  for (const line of geometry.lines) {
    if (!line.name.trim()) problems.push("Every line needs a name.");
    if (lineLength(line) < MIN_LINE_LENGTH)
      problems.push(`${label("Line", line.name)} is too short to detect crossings reliably.`);
  }
  for (const zone of geometry.zones) {
    if (!zone.name.trim()) problems.push("Every zone needs a name.");
    const problem = zoneProblem(zone.polygon);
    if (problem) problems.push(`${label("Zone", zone.name)} ${problem}.`);
  }
  for (const name of [...geometry.lines, ...geometry.zones].map((item) => item.name.trim())) {
    if (name) names.set(name.toLocaleLowerCase(), (names.get(name.toLocaleLowerCase()) ?? 0) + 1);
  }
  for (const [name, count] of names)
    if (count > 1) problems.push(`The name “${name}” is used more than once.`);
  if (geometry.lines.length > MAX_LINES) problems.push(`Use at most ${MAX_LINES} lines.`);
  if (geometry.zones.length > MAX_ZONES) problems.push(`Use at most ${MAX_ZONES} zones.`);
  return problems;
}

/** P01 identifiers are UUIDs; they are kept across versions so events refer to the same item. */
export function newId() {
  return crypto.randomUUID();
}

export function nextName(prefix: "Line" | "Zone", items: (CameraLine | CameraZone)[]) {
  const used = new Set(items.map((item) => item.name.trim().toLocaleLowerCase()));
  let index = items.length + 1;
  while (used.has(`${prefix} ${index}`.toLocaleLowerCase())) index += 1;
  return `${prefix} ${index}`;
}

export function sameGeometry(a: CameraGeometry, b: CameraGeometry) {
  return JSON.stringify(a) === JSON.stringify(b);
}
