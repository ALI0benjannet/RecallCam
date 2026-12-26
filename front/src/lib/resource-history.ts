export type ResourcePoint = { time: number; value: number | null };

/** Preserve missing samples and collector gaps instead of inventing continuity. */
export function resourceSegments(points: ResourcePoint[], ceiling: number) {
  const segments: { x: number; y: number }[][] = [];
  const start = points[0]?.time ?? 0;
  const span = Math.max(1, (points.at(-1)?.time ?? start) - start);
  let current: { x: number; y: number }[] = [];
  let previous: number | null = null;
  for (const point of points) {
    if (
      point.value == null ||
      !Number.isFinite(point.value) ||
      (previous != null && point.time - previous > 90000)
    ) {
      if (current.length) segments.push(current);
      current = [];
    }
    if (point.value != null && Number.isFinite(point.value)) {
      current.push({
        x: 6 + (588 * (point.time - start)) / span,
        y: 124 - (118 * point.value) / Math.max(1, ceiling),
      });
    }
    previous = point.time;
  }
  if (current.length) segments.push(current);
  return segments;
}
