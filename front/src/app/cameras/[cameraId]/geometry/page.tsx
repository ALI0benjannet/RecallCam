"use client";
import Link from "next/link";
import { useParams } from "next/navigation";
import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
  type PointerEvent as ReactPointerEvent,
} from "react";
import {
  ArrowLeft,
  ArrowLeftRight,
  Check,
  History,
  MousePointer2,
  Pentagon,
  RefreshCw,
  Slash,
  Trash2,
  Undo2,
  Upload,
} from "lucide-react";
import { toast } from "sonner";
import { SceneReferenceEditor } from "@/components/scene-reference-editor";
import { useAuth } from "@/components/auth-provider";
import {
  EmptyState,
  formatDate,
  LoadError,
  LoadingRows,
  notifyError,
  PageHeading,
} from "@/components/feedback";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { ApiError, api, errorMessage } from "@/lib/api-client";
import {
  geometryProblems,
  MAX_LINES,
  MAX_ZONE_POINTS,
  MAX_ZONES,
  newId,
  nextName,
  roundPoint,
  sameGeometry,
  zoneProblem,
} from "@/lib/geometry";
import { formatRecorded } from "@/lib/media";
import type {
  Camera,
  CameraConfiguration,
  CameraGeometry,
  NormalizedPoint,
  Video,
} from "@/lib/types";

type Tool = "select" | "line" | "zone";
type Selection = { kind: "line" | "zone"; id: string } | null;
type Handle =
  { kind: "line"; id: string; end: "start" | "end" } | { kind: "zone"; id: string; index: number };

const EMPTY: CameraGeometry = { lines: [], zones: [] };
const NUDGE = 0.005;

function plural(count: number, noun: string) {
  return `${count} ${noun}${count === 1 ? "" : "s"}`;
}

function geometryOf(view: CameraConfiguration | null): CameraGeometry {
  return view ? { lines: view.configuration.lines, zones: view.configuration.zones } : EMPTY;
}

function centroid(points: NormalizedPoint[]): NormalizedPoint {
  return {
    x: points.reduce((sum, point) => sum + point.x, 0) / points.length,
    y: points.reduce((sum, point) => sum + point.y, 0) / points.length,
  };
}

/** Line/zone drawing surface. Geometry is normalized; the SVG uses image pixels for even scaling. */
function GeometryCanvas({
  imageUrl,
  geometry,
  editable,
  tool,
  pending,
  selection,
  onAddPoint,
  onFinishZone,
  onSelect,
  onMoveHandle,
}: {
  imageUrl: string;
  geometry: CameraGeometry;
  editable: boolean;
  tool: Tool;
  pending: NormalizedPoint[];
  selection: Selection;
  onAddPoint: (point: NormalizedPoint) => void;
  onFinishZone: () => void;
  onSelect: (selection: Selection) => void;
  onMoveHandle: (handle: Handle, point: NormalizedPoint) => void;
}) {
  const svgRef = useRef<SVGSVGElement>(null);
  const [size, setSize] = useState<{ width: number; height: number } | null>(null);
  const [renderedWidth, setRenderedWidth] = useState(0);
  const [hover, setHover] = useState<NormalizedPoint | null>(null);
  const [imageFailed, setImageFailed] = useState(false);
  const drag = useRef<Handle | null>(null);
  useEffect(() => {
    const svg = svgRef.current;
    if (!svg) return;
    const observer = new ResizeObserver(([entry]) => setRenderedWidth(entry.contentRect.width));
    observer.observe(svg);
    return () => observer.disconnect();
  }, [size]);
  useEffect(() => {
    setSize(null);
    setImageFailed(false);
  }, [imageUrl]);
  const width = size?.width ?? 16;
  const height = size?.height ?? 9;
  // Convert screen pixels into image-pixel units so strokes and handles keep a constant size.
  const px = renderedWidth ? width / renderedWidth : 1;
  const toImage = (point: NormalizedPoint) => ({ x: point.x * width, y: point.y * height });
  function eventPoint(event: ReactPointerEvent): NormalizedPoint {
    const rect = svgRef.current!.getBoundingClientRect();
    return roundPoint({
      x: (event.clientX - rect.left) / rect.width,
      y: (event.clientY - rect.top) / rect.height,
    });
  }
  function nearFirstPending(point: NormalizedPoint) {
    if (pending.length < 3) return false;
    const first = toImage(pending[0]);
    const current = toImage(point);
    return Math.hypot(first.x - current.x, first.y - current.y) < 12 * px;
  }
  function handleKey(event: ReactKeyboardEvent, handle: Handle, point: NormalizedPoint) {
    const step = event.shiftKey ? NUDGE * 4 : NUDGE;
    const moves: Record<string, [number, number]> = {
      ArrowLeft: [-step, 0],
      ArrowRight: [step, 0],
      ArrowUp: [0, -step],
      ArrowDown: [0, step],
    };
    const move = moves[event.key];
    if (!move) return;
    event.preventDefault();
    onMoveHandle(handle, roundPoint({ x: point.x + move[0], y: point.y + move[1] }));
  }
  function renderHandle(handle: Handle, point: NormalizedPoint, label: string) {
    const position = toImage(point);
    return (
      <circle
        key={`${handle.kind}-${handle.id}-${"end" in handle ? handle.end : handle.index}`}
        cx={position.x}
        cy={position.y}
        r={7 * px}
        className="cursor-grab fill-white stroke-primary outline-none focus-visible:stroke-[var(--amber)]"
        strokeWidth={2.5 * px}
        tabIndex={0}
        role="button"
        aria-label={`${label}. Drag or use arrow keys to move.`}
        onKeyDown={(event) => handleKey(event, handle, point)}
        onPointerDown={(event) => {
          event.stopPropagation();
          (event.target as Element).setPointerCapture(event.pointerId);
          drag.current = handle;
        }}
      />
    );
  }
  const selectedLine =
    selection?.kind === "line"
      ? geometry.lines.find((line) => line.line_id === selection.id)
      : null;
  const selectedZone =
    selection?.kind === "zone"
      ? geometry.zones.find((zone) => zone.zone_id === selection.id)
      : null;
  const drawing = editable && tool !== "select";
  return (
    <div className="overflow-hidden rounded-lg border bg-muted/50">
      {imageFailed ? (
        <p role="alert" className="p-6 text-sm text-destructive">
          The reference frame could not be loaded. Its private link may have expired: reload the
          page to request a new one.
        </p>
      ) : (
        <div
          className="relative w-full select-none"
          style={{ aspectRatio: `${width} / ${height}` }}
        >
          {/* Plain img: the reference frame is a private, short-lived signed storage URL. */}
          <img
            src={imageUrl}
            alt="Reference frame from the selected recording"
            className="absolute inset-0 size-full object-fill"
            draggable={false}
            onLoad={(event) =>
              setSize({
                width: event.currentTarget.naturalWidth,
                height: event.currentTarget.naturalHeight,
              })
            }
            onError={() => setImageFailed(true)}
          />
          {size && (
            <svg
              ref={svgRef}
              viewBox={`0 0 ${width} ${height}`}
              preserveAspectRatio="none"
              className={`absolute inset-0 size-full touch-none ${drawing ? "cursor-crosshair" : ""}`}
              role="application"
              aria-label="Line and zone editor"
              onPointerDown={(event) => {
                if (!drawing || event.button !== 0) return;
                const point = eventPoint(event);
                if (tool === "zone" && nearFirstPending(point)) onFinishZone();
                else onAddPoint(point);
              }}
              onPointerMove={(event) => {
                const point = eventPoint(event);
                if (drag.current) onMoveHandle(drag.current, point);
                else if (drawing && pending.length) setHover(point);
              }}
              onPointerUp={() => {
                drag.current = null;
              }}
              onPointerLeave={() => setHover(null)}
              onDoubleClick={() => {
                if (tool === "zone") onFinishZone();
              }}
            >
              {geometry.zones.map((zone) => {
                const selected = selectedZone?.zone_id === zone.zone_id;
                const invalid = !!zoneProblem(zone.polygon);
                const center = toImage(centroid(zone.polygon));
                return (
                  <g key={zone.zone_id}>
                    <polygon
                      points={zone.polygon.map((p) => `${p.x * width},${p.y * height}`).join(" ")}
                      className={
                        invalid
                          ? "fill-destructive/25 stroke-destructive"
                          : "fill-primary/20 stroke-primary"
                      }
                      strokeWidth={(selected ? 3.5 : 2) * px}
                      strokeDasharray={selected ? `${6 * px} ${4 * px}` : undefined}
                      onPointerDown={(event) => {
                        if (drawing) return;
                        event.stopPropagation();
                        onSelect({ kind: "zone", id: zone.zone_id });
                      }}
                      style={{ cursor: drawing ? undefined : "pointer" }}
                    />
                    <text
                      x={center.x}
                      y={center.y}
                      textAnchor="middle"
                      dominantBaseline="middle"
                      fontSize={13 * px}
                      fontWeight={700}
                      className="pointer-events-none fill-white"
                      stroke="rgba(22,61,50,.85)"
                      strokeWidth={3 * px}
                      paintOrder="stroke"
                    >
                      {zone.name || "Unnamed zone"}
                    </text>
                  </g>
                );
              })}
              {geometry.lines.map((line) => {
                const selected = selectedLine?.line_id === line.line_id;
                const start = toImage(line.start);
                const end = toImage(line.end);
                const dx = end.x - start.x;
                const dy = end.y - start.y;
                const length = Math.hypot(dx, dy) || 1;
                // Positive side = right-hand normal of start→end in y-down image coordinates.
                const sign = line.entry_direction === "negative_to_positive" ? 1 : -1;
                const nx = (-dy / length) * sign;
                const ny = (dx / length) * sign;
                const mid = { x: (start.x + end.x) / 2, y: (start.y + end.y) / 2 };
                const arrow = 34 * px;
                const tip = { x: mid.x + nx * arrow, y: mid.y + ny * arrow };
                const head = 8 * px;
                // A quarter along the line, kept inside the frame so edge labels stay readable.
                const label = {
                  x: Math.min(width - 50 * px, Math.max(50 * px, start.x + dx / 4)),
                  y: Math.max(14 * px, start.y + dy / 4 - 12 * px),
                };
                return (
                  <g key={line.line_id}>
                    <line
                      x1={start.x}
                      y1={start.y}
                      x2={end.x}
                      y2={end.y}
                      stroke="transparent"
                      strokeWidth={16 * px}
                      onPointerDown={(event) => {
                        if (drawing) return;
                        event.stopPropagation();
                        onSelect({ kind: "line", id: line.line_id });
                      }}
                      style={{ cursor: drawing ? undefined : "pointer" }}
                    />
                    <line
                      x1={start.x}
                      y1={start.y}
                      x2={end.x}
                      y2={end.y}
                      stroke="var(--brand-amber)"
                      strokeWidth={(selected ? 4.5 : 3) * px}
                      strokeLinecap="round"
                      className="pointer-events-none"
                    />
                    <g
                      className="pointer-events-none"
                      stroke="var(--brand-amber)"
                      fill="var(--brand-amber)"
                    >
                      <line x1={mid.x} y1={mid.y} x2={tip.x} y2={tip.y} strokeWidth={2.5 * px} />
                      <polygon
                        points={[
                          `${tip.x + nx * head},${tip.y + ny * head}`,
                          `${tip.x - ny * head},${tip.y + nx * head}`,
                          `${tip.x + ny * head},${tip.y - nx * head}`,
                        ].join(" ")}
                        stroke="none"
                      />
                    </g>
                    <text
                      x={tip.x + nx * 16 * px}
                      y={tip.y + ny * 16 * px}
                      textAnchor="middle"
                      dominantBaseline="middle"
                      fontSize={11 * px}
                      fontWeight={800}
                      className="pointer-events-none fill-white"
                      stroke="rgba(22,61,50,.85)"
                      strokeWidth={3 * px}
                      paintOrder="stroke"
                    >
                      IN
                    </text>
                    <text
                      x={label.x}
                      y={label.y}
                      textAnchor="middle"
                      fontSize={12 * px}
                      fontWeight={700}
                      className="pointer-events-none fill-white"
                      stroke="rgba(22,61,50,.85)"
                      strokeWidth={3 * px}
                      paintOrder="stroke"
                    >
                      {line.name || "Unnamed line"}
                    </text>
                  </g>
                );
              })}
              {pending.length > 0 && (
                <g className="pointer-events-none">
                  <polyline
                    points={[...pending, ...(hover ? [hover] : [])]
                      .map((p) => `${p.x * width},${p.y * height}`)
                      .join(" ")}
                    fill="none"
                    stroke={tool === "line" ? "var(--brand-amber)" : "var(--primary)"}
                    strokeWidth={2.5 * px}
                    strokeDasharray={`${6 * px} ${4 * px}`}
                  />
                  {pending.map((point, index) => {
                    const position = toImage(point);
                    return (
                      <circle
                        key={index}
                        cx={position.x}
                        cy={position.y}
                        r={(index === 0 && pending.length >= 3 ? 8 : 5) * px}
                        className="fill-white stroke-primary"
                        strokeWidth={2 * px}
                      />
                    );
                  })}
                </g>
              )}
              {editable &&
                tool === "select" &&
                selectedLine && [
                  renderHandle(
                    { kind: "line", id: selectedLine.line_id, end: "start" },
                    selectedLine.start,
                    `Start of ${selectedLine.name}`,
                  ),
                  renderHandle(
                    { kind: "line", id: selectedLine.line_id, end: "end" },
                    selectedLine.end,
                    `End of ${selectedLine.name}`,
                  ),
                ]}
              {editable &&
                tool === "select" &&
                selectedZone?.polygon.map((point, index) =>
                  renderHandle(
                    { kind: "zone", id: selectedZone.zone_id, index },
                    point,
                    `Point ${index + 1} of ${selectedZone.name}`,
                  ),
                )}
            </svg>
          )}
          {!size && <div className="absolute inset-0 animate-pulse bg-muted" aria-hidden />}
        </div>
      )}
    </div>
  );
}

function ConfigurationHistory({ cameraId, revision }: { cameraId: string; revision: number }) {
  const [items, setItems] = useState<CameraConfiguration[] | null>(null);
  const [error, setError] = useState("");
  const load = useCallback(async () => {
    setError("");
    try {
      const page = await api.cameraConfigurations(
        cameraId,
        new URLSearchParams({ page: "1", page_size: "10" }),
      );
      setItems(page.items);
    } catch (err) {
      setError(errorMessage(err));
    }
  }, [cameraId]);
  useEffect(() => {
    void load();
  }, [load, revision]);
  return (
    <section className="panel mt-6" aria-labelledby="geometry-history">
      <div className="panel-header">
        <div>
          <h2 id="geometry-history" className="panel-title flex items-center gap-2">
            <History className="size-4" /> Version history
          </h2>
          <p className="panel-description">
            Saved versions are never changed. Processing jobs keep the version they started with.
          </p>
        </div>
      </div>
      {error ? (
        <LoadError message={error} retry={() => void load()} />
      ) : !items ? (
        <LoadingRows label="Loading versions" />
      ) : !items.length ? (
        <p className="px-5 pb-5 text-sm text-muted-foreground">No version has been saved yet.</p>
      ) : (
        <ol className="divide-y">
          {items.map((item) => (
            <li
              key={item.configuration.configuration_id}
              className="flex flex-wrap items-baseline gap-x-4 gap-y-1 px-5 py-3 text-sm"
            >
              <span className="font-semibold">Version {item.configuration.version}</span>
              <span className="text-xs text-muted-foreground">
                {plural(item.configuration.lines.length, "line")} ·{" "}
                {plural(item.configuration.zones.length, "zone")}
              </span>
              <span className="text-xs text-muted-foreground">
                {item.created_by_name} · {formatDate(item.created_at)}
              </span>
              {item.note && <span className="w-full text-xs leading-5">{item.note}</span>}
            </li>
          ))}
        </ol>
      )}
    </section>
  );
}

export default function CameraGeometryPage() {
  const { cameraId } = useParams<{ cameraId: string }>();
  const { user } = useAuth();
  const canManage = user?.permissions.includes("cameras:manage") ?? false;
  const [camera, setCamera] = useState<Camera | null>(null);
  const [saved, setSaved] = useState<CameraConfiguration | null>(null);
  const [recordings, setRecordings] = useState<Video[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState("");
  const [referenceId, setReferenceId] = useState<string | null>(null);
  const [draft, setDraft] = useState<CameraGeometry>(EMPTY);
  const [tool, setTool] = useState<Tool>("select");
  const [pending, setPending] = useState<NormalizedPoint[]>([]);
  const [selection, setSelection] = useState<Selection>(null);
  const [note, setNote] = useState("");
  const [saving, setSaving] = useState(false);
  const [conflict, setConflict] = useState("");
  const [historyRevision, setHistoryRevision] = useState(0);

  const load = useCallback(async () => {
    setLoading(true);
    setLoadError("");
    setConflict("");
    try {
      const [cameraResult, current, videos] = await Promise.all([
        api.camera(cameraId),
        api.cameraConfiguration(cameraId),
        api.videos(
          new URLSearchParams({
            camera_id: cameraId,
            upload_state: "ready",
            page: "1",
            page_size: "50",
          }),
        ),
      ]);
      setCamera(cameraResult);
      setSaved(current.current);
      setDraft(geometryOf(current.current));
      const usable = videos.items.filter((video) => video.thumbnail_url && video.width);
      setRecordings(usable);
      setReferenceId(current.current?.reference_video_id ?? usable[0]?.video_id ?? null);
      setPending([]);
      setSelection(null);
      setTool("select");
    } catch (err) {
      setLoadError(errorMessage(err));
      notifyError(err);
    } finally {
      setLoading(false);
    }
  }, [cameraId]);
  useEffect(() => {
    void load();
  }, [load]);

  const editable = canManage && !!camera?.is_active;
  const dirty =
    !sameGeometry(draft, geometryOf(saved)) ||
    (referenceId !== null && referenceId !== (saved?.reference_video_id ?? null));
  const problems = useMemo(() => geometryProblems(draft), [draft]);
  useEffect(() => {
    if (!dirty) return;
    const warn = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  const reference = recordings.find((video) => video.video_id === referenceId);
  const imageUrl =
    reference?.thumbnail_url ??
    (referenceId && referenceId === saved?.reference_video_id
      ? saved.reference_thumbnail_url
      : null);

  const finishZone = useCallback(() => {
    if (pending.length < 3) {
      toast.error("A zone needs at least 3 points.");
      return;
    }
    const problem = zoneProblem(pending);
    if (problem) {
      toast.error(`This zone ${problem}. Adjust the points or press Esc to cancel.`);
      return;
    }
    const zone = {
      zone_id: newId(),
      name: nextName("Zone", draft.zones),
      polygon: pending,
    };
    setDraft({ ...draft, zones: [...draft.zones, zone] });
    setSelection({ kind: "zone", id: zone.zone_id });
    setPending([]);
    setTool("select");
  }, [pending, draft]);

  function addPoint(point: NormalizedPoint) {
    if (tool === "line") {
      if (!pending.length) {
        setPending([point]);
        return;
      }
      const line = {
        line_id: newId(),
        name: nextName("Line", draft.lines),
        start: pending[0],
        end: point,
        entry_direction: "negative_to_positive" as const,
      };
      if (Math.hypot(point.x - pending[0].x, point.y - pending[0].y) < 0.02) {
        toast.error("This line is too short. Click further from its starting point.");
        return;
      }
      setDraft((current) => ({ ...current, lines: [...current.lines, line] }));
      setSelection({ kind: "line", id: line.line_id });
      setPending([]);
      setTool("select");
      toast.success("Line added. Check the IN arrow points to the entry side.");
    } else if (tool === "zone") {
      if (pending.length >= MAX_ZONE_POINTS) {
        toast.error(`A zone can have at most ${MAX_ZONE_POINTS} points.`);
        return;
      }
      setPending((points) => [...points, point]);
    }
  }

  function moveHandle(handle: Handle, point: NormalizedPoint) {
    setDraft((current) =>
      handle.kind === "line"
        ? {
            ...current,
            lines: current.lines.map((line) =>
              line.line_id === handle.id ? { ...line, [handle.end]: point } : line,
            ),
          }
        : {
            ...current,
            zones: current.zones.map((zone) =>
              zone.zone_id === handle.id
                ? { ...zone, polygon: zone.polygon.map((p, i) => (i === handle.index ? point : p)) }
                : zone,
            ),
          },
    );
  }

  function chooseTool(next: Tool) {
    if (next === "line" && draft.lines.length >= MAX_LINES) {
      toast.error(`A camera can have at most ${MAX_LINES} lines.`);
      return;
    }
    if (next === "zone" && draft.zones.length >= MAX_ZONES) {
      toast.error(`A camera can have at most ${MAX_ZONES} zones.`);
      return;
    }
    setPending([]);
    setTool(next);
    if (next !== "select") setSelection(null);
  }

  useEffect(() => {
    function onKey(event: KeyboardEvent) {
      const target = event.target as HTMLElement | null;
      if (target?.closest("input, textarea, [role='combobox']")) return;
      if (event.key === "Escape" && (pending.length || tool !== "select")) {
        setPending([]);
        setTool("select");
      } else if (event.key === "Enter" && tool === "zone") {
        event.preventDefault();
        finishZone();
      } else if (event.key === "Backspace" && pending.length) {
        event.preventDefault();
        setPending((points) => points.slice(0, -1));
      }
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [pending.length, tool, finishZone]);

  function rename(kind: "line" | "zone", id: string, name: string) {
    setDraft((current) =>
      kind === "line"
        ? { ...current, lines: current.lines.map((l) => (l.line_id === id ? { ...l, name } : l)) }
        : { ...current, zones: current.zones.map((z) => (z.zone_id === id ? { ...z, name } : z)) },
    );
  }
  function remove(kind: "line" | "zone", id: string) {
    setDraft((current) =>
      kind === "line"
        ? { ...current, lines: current.lines.filter((line) => line.line_id !== id) }
        : { ...current, zones: current.zones.filter((zone) => zone.zone_id !== id) },
    );
    if (selection?.id === id) setSelection(null);
  }
  function flip(id: string) {
    setDraft((current) => ({
      ...current,
      lines: current.lines.map((line) =>
        line.line_id === id
          ? {
              ...line,
              entry_direction:
                line.entry_direction === "negative_to_positive"
                  ? "positive_to_negative"
                  : "negative_to_positive",
            }
          : line,
      ),
    }));
  }

  async function save() {
    if (!referenceId || problems.length) return;
    setSaving(true);
    setConflict("");
    const geometry: CameraGeometry = {
      lines: draft.lines.map((line) => ({ ...line, name: line.name.trim() })),
      zones: draft.zones.map((zone) => ({ ...zone, name: zone.name.trim() })),
    };
    try {
      const result = await api.createCameraConfiguration(cameraId, {
        base_version: saved?.configuration.version ?? 0,
        reference_video_id: referenceId,
        ...geometry,
        note: note.trim() || null,
      });
      setSaved(result);
      setDraft(geometryOf(result));
      setNote("");
      setHistoryRevision((n) => n + 1);
      toast.success(`Lines and zones saved as version ${result.configuration.version}.`);
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) setConflict(err.message);
      notifyError(err);
    } finally {
      setSaving(false);
    }
  }

  if (loading) return <LoadingRows label="Loading camera lines and zones" />;
  if (loadError || !camera)
    return <LoadError message={loadError || "Camera not found."} retry={() => void load()} />;

  const toolHelp =
    tool === "line"
      ? pending.length
        ? "Click where the line ends."
        : "Click where the line starts. Draw it across the doorway or passage you want to count."
      : tool === "zone"
        ? "Click to add corners. Click the first point, double-click or press Enter to close. Backspace removes the last point; Esc cancels."
        : editable
          ? "Select a line or zone to move its points. Arrow keys nudge the focused point."
          : "Lines and zones are shown read-only.";

  return (
    <>
      <Link
        href="/cameras"
        className="mb-4 inline-flex items-center gap-1.5 text-xs text-muted-foreground hover:text-primary"
      >
        <ArrowLeft className="size-3.5" /> Cameras
      </Link>
      <PageHeading
        title={`Camera settings · ${camera.name}`}
        description="Mark lines and zones for activity measurements and describe the fixed surroundings for future captions."
      />
      {!camera.is_active && (
        <p className="mb-5 rounded-lg border bg-muted/60 p-4 text-sm">
          This camera is archived. Restore it before changing its lines and zones.
        </p>
      )}
      {!recordings.length && !saved?.reference_thumbnail_url ? (
        <div className="panel">
          <EmptyState
            title="No reference frame yet"
            description="Lines and zones are drawn on a frame from this camera. Upload a recording from this camera first; its thumbnail becomes the reference frame."
            action={
              user?.permissions.includes("videos:manage") ? (
                <Button asChild variant="outline">
                  <Link href="/upload">
                    <Upload className="size-4" /> Upload a recording
                  </Link>
                </Button>
              ) : undefined
            }
          />
        </div>
      ) : (
        <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_320px]">
          <section className="panel p-4" aria-label="Drawing area">
            <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
              {editable ? (
                <div className="flex flex-wrap gap-1.5" role="toolbar" aria-label="Drawing tools">
                  <Button
                    size="sm"
                    variant={tool === "select" ? "default" : "outline"}
                    aria-pressed={tool === "select"}
                    onClick={() => chooseTool("select")}
                  >
                    <MousePointer2 className="size-4" /> Select
                  </Button>
                  <Button
                    size="sm"
                    variant={tool === "line" ? "default" : "outline"}
                    aria-pressed={tool === "line"}
                    onClick={() => chooseTool("line")}
                  >
                    <Slash className="size-4" /> Add line
                  </Button>
                  <Button
                    size="sm"
                    variant={tool === "zone" ? "default" : "outline"}
                    aria-pressed={tool === "zone"}
                    onClick={() => chooseTool("zone")}
                  >
                    <Pentagon className="size-4" /> Add zone
                  </Button>
                  {/* Always laid out so the drawing area never shifts while points are being placed. */}
                  <Button
                    size="sm"
                    variant="secondary"
                    onClick={finishZone}
                    disabled={pending.length < 3}
                    aria-hidden={tool !== "zone"}
                    tabIndex={tool === "zone" ? undefined : -1}
                    className={tool === "zone" ? "" : "invisible"}
                  >
                    <Check className="size-4" /> Finish zone
                  </Button>
                </div>
              ) : (
                <span />
              )}
              <div className="w-full sm:w-64">
                <Label htmlFor="reference-recording" className="sr-only">
                  Reference recording
                </Label>
                <Select
                  value={referenceId ?? undefined}
                  onValueChange={setReferenceId}
                  disabled={!editable}
                >
                  <SelectTrigger
                    id="reference-recording"
                    className="w-full"
                    aria-label="Reference recording"
                  >
                    <SelectValue placeholder="Choose a reference recording" />
                  </SelectTrigger>
                  <SelectContent>
                    {referenceId && !reference && saved?.reference_video_id === referenceId && (
                      <SelectItem value={referenceId}>Saved reference recording</SelectItem>
                    )}
                    {recordings.map((video) => (
                      <SelectItem key={video.video_id} value={video.video_id}>
                        {video.title} ·{" "}
                        {formatRecorded(video.recording_start, video.recording_timezone)}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
            </div>
            <p
              className="mb-3 min-h-[3.75rem] text-xs leading-5 text-muted-foreground"
              aria-live="polite"
            >
              {toolHelp}
            </p>
            {imageUrl ? (
              <GeometryCanvas
                imageUrl={imageUrl}
                geometry={draft}
                editable={editable}
                tool={tool}
                pending={pending}
                selection={selection}
                onAddPoint={addPoint}
                onFinishZone={finishZone}
                onSelect={setSelection}
                onMoveHandle={moveHandle}
              />
            ) : (
              <p role="alert" className="rounded-lg border p-6 text-sm text-muted-foreground">
                The saved reference recording is no longer available. Choose another recording from
                this camera; existing coordinates remain valid for the same viewpoint.
              </p>
            )}
            <p className="mt-3 text-xs leading-5 text-muted-foreground">
              Coordinates are stored relative to the frame, so they apply to every recording of this
              fixed viewpoint, whatever its resolution. If the camera is moved or re-aimed, save a
              new version.
            </p>
          </section>
          <aside className="space-y-6">
            <section className="panel" aria-labelledby="geometry-items">
              <div className="panel-header">
                <div>
                  <h2 id="geometry-items" className="panel-title">
                    Lines and zones
                  </h2>
                  <p className="panel-description">
                    {saved
                      ? `Version ${saved.configuration.version} · ${saved.created_by_name} · ${formatDate(saved.created_at)}`
                      : "Nothing saved yet."}
                  </p>
                </div>
              </div>
              <div className="space-y-4 px-5 pb-5">
                {!draft.lines.length && !draft.zones.length && (
                  <p className="text-sm text-muted-foreground">
                    {editable
                      ? "Use Add line for entrances and Add zone for areas such as a parking bay."
                      : "This camera has no lines or zones."}
                  </p>
                )}
                {draft.lines.map((line) => {
                  const selected = selection?.kind === "line" && selection.id === line.line_id;
                  return (
                    <div
                      key={line.line_id}
                      className={`rounded-lg border p-3 ${selected ? "border-primary bg-highlight/40" : ""}`}
                      onClick={() => setSelection({ kind: "line", id: line.line_id })}
                    >
                      <div className="flex items-center gap-2">
                        <Slash className="size-4 shrink-0 text-[var(--amber)]" />
                        <Label htmlFor={`name-${line.line_id}`} className="sr-only">
                          Line name
                        </Label>
                        <Input
                          id={`name-${line.line_id}`}
                          value={line.name}
                          maxLength={80}
                          disabled={!editable}
                          onChange={(event) => rename("line", line.line_id, event.target.value)}
                          className="h-8"
                        />
                        {editable && (
                          <Button
                            variant="ghost"
                            size="icon-sm"
                            aria-label={`Delete ${line.name}`}
                            title="Delete line"
                            onClick={(event) => {
                              event.stopPropagation();
                              remove("line", line.line_id);
                            }}
                          >
                            <Trash2 className="size-4 text-destructive" />
                          </Button>
                        )}
                      </div>
                      <div className="mt-2 flex items-center justify-between gap-2 text-xs text-muted-foreground">
                        <span>Crossing toward the IN arrow counts as an entry.</span>
                        {editable && (
                          <Button
                            variant="outline"
                            size="xs"
                            onClick={(event) => {
                              event.stopPropagation();
                              flip(line.line_id);
                            }}
                          >
                            <ArrowLeftRight /> Flip
                          </Button>
                        )}
                      </div>
                    </div>
                  );
                })}
                {draft.zones.map((zone) => {
                  const selected = selection?.kind === "zone" && selection.id === zone.zone_id;
                  return (
                    <div
                      key={zone.zone_id}
                      className={`rounded-lg border p-3 ${selected ? "border-primary bg-highlight/40" : ""}`}
                      onClick={() => setSelection({ kind: "zone", id: zone.zone_id })}
                    >
                      <div className="flex items-center gap-2">
                        <Pentagon className="size-4 shrink-0 text-primary" />
                        <Label htmlFor={`name-${zone.zone_id}`} className="sr-only">
                          Zone name
                        </Label>
                        <Input
                          id={`name-${zone.zone_id}`}
                          value={zone.name}
                          maxLength={80}
                          disabled={!editable}
                          onChange={(event) => rename("zone", zone.zone_id, event.target.value)}
                          className="h-8"
                        />
                        {editable && (
                          <Button
                            variant="ghost"
                            size="icon-sm"
                            aria-label={`Delete ${zone.name}`}
                            title="Delete zone"
                            onClick={(event) => {
                              event.stopPropagation();
                              remove("zone", zone.zone_id);
                            }}
                          >
                            <Trash2 className="size-4 text-destructive" />
                          </Button>
                        )}
                      </div>
                      <p className="mt-2 text-xs text-muted-foreground">
                        {plural(zone.polygon.length, "point")}
                      </p>
                    </div>
                  );
                })}
              </div>
            </section>
            {editable && (
              <section className="panel p-5" aria-labelledby="geometry-save">
                <h2 id="geometry-save" className="panel-title mb-3">
                  Save
                </h2>
                {problems.length > 0 && (
                  <ul
                    role="alert"
                    className="mb-3 list-disc space-y-1 pl-5 text-xs leading-5 text-destructive"
                  >
                    {problems.map((problem) => (
                      <li key={problem}>{problem}</li>
                    ))}
                  </ul>
                )}
                {conflict && (
                  <div
                    role="alert"
                    className="mb-3 space-y-2 rounded-lg border border-destructive/40 p-3 text-xs leading-5"
                  >
                    <p className="text-destructive">{conflict}</p>
                    <Button size="xs" variant="outline" onClick={() => void load()}>
                      <RefreshCw /> Reload latest (discards your changes)
                    </Button>
                  </div>
                )}
                <div className="form-field">
                  <Label htmlFor="geometry-note">
                    What changed?{" "}
                    <span className="font-normal text-muted-foreground">(optional)</span>
                  </Label>
                  <Input
                    id="geometry-note"
                    value={note}
                    maxLength={300}
                    onChange={(event) => setNote(event.target.value)}
                    placeholder="e.g. Moved the door line after re-aiming"
                    disabled={saving}
                  />
                </div>
                <div className="mt-4 flex flex-wrap gap-2">
                  <Button
                    onClick={() => void save()}
                    disabled={
                      saving || !dirty || problems.length > 0 || !referenceId || pending.length > 0
                    }
                  >
                    {saving
                      ? "Saving…"
                      : `Save as version ${(saved?.configuration.version ?? 0) + 1}`}
                  </Button>
                  <Button
                    variant="outline"
                    disabled={saving || !dirty}
                    onClick={() => {
                      setDraft(geometryOf(saved));
                      setReferenceId(saved?.reference_video_id ?? recordings[0]?.video_id ?? null);
                      setPending([]);
                      setSelection(null);
                      setTool("select");
                    }}
                  >
                    <Undo2 className="size-4" /> Discard changes
                  </Button>
                </div>
                {!dirty && (
                  <p className="mt-3 text-xs text-muted-foreground">No unsaved changes.</p>
                )}
              </section>
            )}
          </aside>
        </div>
      )}
      <SceneReferenceEditor
        key={cameraId}
        cameraId={cameraId}
        editable={editable}
        recording={reference}
        hasRecordings={recordings.length > 0}
      />
      <ConfigurationHistory cameraId={cameraId} revision={historyRevision} />
    </>
  );
}
