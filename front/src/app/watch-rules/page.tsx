"use client";

import { useCallback, useEffect, useState, type FormEvent } from "react";
import { Pause, Play, Plus, Pencil, Trash2, RefreshCw } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  AlertDialog,
  AlertDialogContent,
  AlertDialogHeader,
  AlertDialogTitle,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogCancel,
} from "@/components/ui/alert-dialog";
import { EmptyState, PageHeading } from "@/components/feedback";
import { api, errorMessage } from "@/lib/api-client";
import { watches, type RuleInput, type WatchRule } from "@/lib/watch-rules";
import type { Camera, CameraGeometry } from "@/lib/types";

const days = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const events = ["ENTRY", "EXIT", "ZONE_ENTER", "ZONE_EXIT", "STOP", "DWELL", "LOITERING"];
const blank: RuleInput = {
  name: "",
  purpose: "",
  description: "",
  kind: "event",
  camera_id: "",
  enabled: true,
  email_enabled: false,
  include_historical: false,
  event_type: "ENTRY",
  subject: null,
  line_id: null,
  zone_id: null,
  min_duration_seconds: 0,
  min_confidence: 0.65,
  daily_start: null,
  daily_end: null,
  weekdays: [0, 1, 2, 3, 4, 5, 6],
  date_start: null,
  date_end: null,
};

export default function WatchRulesPage() {
  const [data, setData] = useState<Awaited<ReturnType<typeof watches.list>> | null>(null);
  const [cameras, setCameras] = useState<Camera[]>([]);
  const [geometry, setGeometry] = useState<CameraGeometry | null>(null);
  const [geometryError, setGeometryError] = useState("");
  const [error, setError] = useState("");
  const [editing, setEditing] = useState<WatchRule | "new" | null>(null);
  const [form, setForm] = useState<RuleInput>(blank);
  const [busy, setBusy] = useState(false);
  const [deleting, setDeleting] = useState<WatchRule | null>(null);
  const load = useCallback(async () => {
    try {
      const [rules, cameraPage] = await Promise.all([
        watches.list(),
        api.cameras(new URLSearchParams({ page_size: "100" })),
      ]);
      setData(rules);
      setCameras(cameraPage.items);
      setError("");
    } catch (err) {
      const message = errorMessage(err);
      setError(message);
      toast.error(message, { id: "watch-rules-load" });
    }
  }, []);
  useEffect(() => {
    void load();
  }, [load]);
  const patch = <K extends keyof RuleInput>(key: K, value: RuleInput[K]) =>
    setForm((old) => ({ ...old, [key]: value }));
  const camera = cameras.find((c) => c.camera_id === form.camera_id);
  useEffect(() => {
    if (!editing || !form.camera_id || form.kind !== "event") return;
    let alive = true;
    setGeometry(null);
    setGeometryError("");
    api
      .cameraConfiguration(form.camera_id)
      .then((value) => {
        if (alive) setGeometry(value.current?.configuration ?? { lines: [], zones: [] });
      })
      .catch((err) => {
        if (alive) {
          setGeometryError(errorMessage(err));
          toast.error(errorMessage(err));
        }
      });
    return () => {
      alive = false;
    };
  }, [editing, form.camera_id, form.kind]);
  function edit(item: WatchRule | "new") {
    setEditing(item);
    if (item === "new") setForm({ ...blank, camera_id: cameras[0]?.camera_id ?? "" });
    else {
      const {
        rule_id: _id,
        version: _version,
        timezone: _zone,
        created_at: _at,
        last_evaluation: _last,
        ...configuration
      } = item;
      setForm(configuration);
    }
  }
  async function save(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    try {
      await watches.save(form, editing && editing !== "new" ? editing : undefined);
      toast.success("Watch rule saved.");
      setEditing(null);
      await load();
    } catch (err) {
      toast.error(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }
  async function action(work: () => Promise<unknown>, message: string) {
    setBusy(true);
    try {
      await work();
      toast.success(message);
      setDeleting(null);
      await load();
    } catch (err) {
      toast.error(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="space-y-6">
      <PageHeading
        title="Watch rules"
        description="Check newly indexed recordings for saved conditions and keep the evidence."
        action={
          !editing && (
            <Button onClick={() => edit("new")} disabled={!cameras.length || !!error}>
              <Plus className="size-4" />
              Create rule
            </Button>
          )
        }
      />
      {data && !data.evaluation_enabled && (
        <div className="rounded-xl border bg-sage px-5 py-4 text-sm leading-6">
          Rule management is available. Automatic evaluation is paused until standing queries are
          enabled for this deployment.
        </div>
      )}
      {error && (
        <div className="panel space-y-3 p-5" role="alert">
          <p>{error}</p>
          <Button variant="outline" onClick={() => void load()}>
            Retry
          </Button>
        </div>
      )}
      {editing ? (
        <form onSubmit={save} className="panel">
          <div className="panel-header">
            <h2 className="panel-title">
              {editing === "new" ? "Create watch rule" : "Edit watch rule"}
            </h2>
            <p className="panel-description">
              Recording times use the selected camera’s timezone. Uploads alone never trigger a
              search.
            </p>
          </div>
          <div className="grid gap-7 p-5 sm:p-6 lg:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
            <fieldset disabled={busy} className="min-w-0 space-y-5">
              <legend className="mb-4 text-sm font-semibold">Condition</legend>
              <div className="space-y-2">
                <Label htmlFor="rule-name">Rule name</Label>
                <Input
                  id="rule-name"
                  required
                  maxLength={120}
                  value={form.name}
                  onChange={(e) => patch("name", e.target.value)}
                />
              </div>
              <div className="space-y-2">
                <Label htmlFor="rule-camera">Camera</Label>
                <Select
                  value={form.camera_id}
                  onValueChange={(v) =>
                    setForm((old) => ({ ...old, camera_id: v, line_id: null, zone_id: null }))
                  }
                >
                  <SelectTrigger id="rule-camera" className="w-full">
                    <SelectValue placeholder="Choose a camera" />
                  </SelectTrigger>
                  <SelectContent>
                    {cameras.map((c) => (
                      <SelectItem key={c.camera_id} value={c.camera_id}>
                        {c.name}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
                <p className="text-xs text-muted-foreground">
                  {camera?.timezone ?? "Choose a camera to see its recording timezone."}
                </p>
              </div>
              <div className="space-y-2">
                <Label htmlFor="rule-kind">Match using</Label>
                <Select
                  value={form.kind}
                  onValueChange={(kind: "event" | "semantic") =>
                    setForm((old) => ({
                      ...old,
                      kind,
                      description: "",
                      event_type: kind === "event" ? "ENTRY" : null,
                      subject: null,
                      line_id: null,
                      zone_id: null,
                      min_duration_seconds: 0,
                    }))
                  }
                >
                  <SelectTrigger id="rule-kind" className="w-full">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="event">Structured CV event</SelectItem>
                    <SelectItem value="semantic">Natural-language description</SelectItem>
                  </SelectContent>
                </Select>
              </div>
              {form.kind === "event" ? (
                <>
                  <div className="grid gap-4 sm:grid-cols-2">
                    <div className="space-y-2">
                      <Label htmlFor="rule-event">Event</Label>
                      <Select
                        value={form.event_type ?? "ENTRY"}
                        onValueChange={(v) =>
                          setForm((old) => ({
                            ...old,
                            event_type: v,
                            min_duration_seconds: 0,
                            line_id: null,
                            zone_id: null,
                          }))
                        }
                      >
                        <SelectTrigger id="rule-event" className="w-full">
                          <SelectValue />
                        </SelectTrigger>
                        <SelectContent>
                          {events.map((v) => (
                            <SelectItem key={v} value={v}>
                              {v.replaceAll("_", " ")}
                            </SelectItem>
                          ))}
                        </SelectContent>
                      </Select>
                    </div>
                    <div className="space-y-2">
                      <Label htmlFor="rule-subject">Object</Label>
                      <Select
                        value={form.subject?.class ?? "any"}
                        onValueChange={(v) => patch("subject", v === "any" ? null : { class: v })}
                      >
                        <SelectTrigger id="rule-subject" className="w-full">
                          <SelectValue />
                        </SelectTrigger>
                        <SelectContent>
                          {[
                            "any",
                            "person",
                            "car",
                            "motorcycle",
                            "bicycle",
                            "backpack",
                            "handbag",
                            "suitcase",
                          ].map((v) => (
                            <SelectItem key={v} value={v}>
                              {v === "any" ? "Any detected object" : v}
                            </SelectItem>
                          ))}
                        </SelectContent>
                      </Select>
                    </div>
                  </div>
                  {["STOP", "DWELL", "LOITERING"].includes(form.event_type ?? "") && (
                    <div className="space-y-2">
                      <Label htmlFor="rule-duration">
                        Minimum duration inside the schedule (seconds)
                      </Label>
                      <Input
                        id="rule-duration"
                        type="number"
                        min={0}
                        max={86400}
                        value={form.min_duration_seconds}
                        onChange={(e) => patch("min_duration_seconds", Number(e.target.value))}
                      />
                    </div>
                  )}
                  <div className="grid gap-4 sm:grid-cols-2">
                    <div className="space-y-2">
                      <Label htmlFor="rule-line">Line (optional)</Label>
                      <Select
                        value={form.line_id ?? "any"}
                        onValueChange={(v) => patch("line_id", v === "any" ? null : v)}
                        disabled={!geometry || !["ENTRY", "EXIT"].includes(form.event_type ?? "")}
                      >
                        <SelectTrigger id="rule-line" className="w-full">
                          <SelectValue placeholder="Any line" />
                        </SelectTrigger>
                        <SelectContent>
                          <SelectItem value="any">Any line</SelectItem>
                          {form.line_id &&
                            !geometry?.lines.some((line) => line.line_id === form.line_id) && (
                              <SelectItem value={form.line_id}>Previously saved line</SelectItem>
                            )}
                          {geometry?.lines.map((line) => (
                            <SelectItem key={line.line_id} value={line.line_id}>
                              {line.name}
                            </SelectItem>
                          ))}
                        </SelectContent>
                      </Select>
                    </div>
                    <div className="space-y-2">
                      <Label htmlFor="rule-zone">Zone (optional)</Label>
                      <Select
                        value={form.zone_id ?? "any"}
                        onValueChange={(v) => patch("zone_id", v === "any" ? null : v)}
                        disabled={!geometry || ["ENTRY", "EXIT"].includes(form.event_type ?? "")}
                      >
                        <SelectTrigger id="rule-zone" className="w-full">
                          <SelectValue placeholder="Any zone" />
                        </SelectTrigger>
                        <SelectContent>
                          <SelectItem value="any">Any zone</SelectItem>
                          {form.zone_id &&
                            !geometry?.zones.some((zone) => zone.zone_id === form.zone_id) && (
                              <SelectItem value={form.zone_id}>Previously saved zone</SelectItem>
                            )}
                          {geometry?.zones.map((zone) => (
                            <SelectItem key={zone.zone_id} value={zone.zone_id}>
                              {zone.name}
                            </SelectItem>
                          ))}
                        </SelectContent>
                      </Select>
                    </div>
                  </div>
                  {geometryError && (
                    <p role="alert" className="text-xs text-destructive">
                      Line and zone options could not load. Reopen the editor to retry.
                    </p>
                  )}
                  <p className="text-xs leading-5 text-muted-foreground">
                    Uses persisted CV events directly. No LLM request is needed for evaluation.
                  </p>
                </>
              ) : (
                <div className="space-y-2">
                  <Label htmlFor="rule-description">Describe the occurrence</Label>
                  <Textarea
                    id="rule-description"
                    required
                    maxLength={1000}
                    value={form.description}
                    onChange={(e) => patch("description", e.target.value)}
                    placeholder="A person leaves a package beside the door"
                  />
                  <p className="text-xs leading-5 text-muted-foreground">
                    Uses search and AI checks against stored captions. Set dates and times in the
                    schedule, not in this description. Matches depend on recorded evidence quality.
                  </p>
                </div>
              )}
              <div className="space-y-2">
                <Label htmlFor="rule-purpose">Reason for this watch</Label>
                <Input
                  id="rule-purpose"
                  required
                  minLength={3}
                  maxLength={300}
                  value={form.purpose}
                  onChange={(e) => patch("purpose", e.target.value)}
                />
              </div>
            </fieldset>
            <fieldset disabled={busy} className="min-w-0 space-y-5">
              <legend className="mb-4 text-sm font-semibold">Schedule & delivery</legend>
              <div className="grid gap-4 sm:grid-cols-2">
                <div className="space-y-2">
                  <Label htmlFor="rule-start">Daily from (optional)</Label>
                  <Input
                    id="rule-start"
                    type="time"
                    value={form.daily_start ?? ""}
                    onChange={(e) => patch("daily_start", e.target.value || null)}
                  />
                </div>
                <div className="space-y-2">
                  <Label htmlFor="rule-end">Daily until (optional)</Label>
                  <Input
                    id="rule-end"
                    type="time"
                    value={form.daily_end ?? ""}
                    onChange={(e) => patch("daily_end", e.target.value || null)}
                  />
                </div>
              </div>
              <p className="text-xs leading-5 text-muted-foreground">
                Leave both blank for all day. An end time earlier than the start continues into the
                next day.
              </p>
              <div className="space-y-2">
                <Label>Days (overnight schedules belong to the starting day)</Label>
                <div className="flex flex-wrap gap-2">
                  {days.map((day, i) => (
                    <label
                      key={day}
                      className="flex items-center gap-2 rounded-lg border px-2.5 py-2 text-xs"
                    >
                      <input
                        type="checkbox"
                        className="accent-primary"
                        checked={form.weekdays.includes(i)}
                        onChange={(e) =>
                          patch(
                            "weekdays",
                            e.target.checked
                              ? [...form.weekdays, i].sort()
                              : form.weekdays.filter((d) => d !== i),
                          )
                        }
                      />
                      {day}
                    </label>
                  ))}
                </div>
              </div>
              <div className="grid gap-4 sm:grid-cols-2">
                <div className="space-y-2">
                  <Label htmlFor="rule-date-start">First recording date</Label>
                  <Input
                    id="rule-date-start"
                    type="date"
                    value={form.date_start ?? ""}
                    onChange={(e) => patch("date_start", e.target.value || null)}
                  />
                </div>
                <div className="space-y-2">
                  <Label htmlFor="rule-date-end">Last recording date</Label>
                  <Input
                    id="rule-date-end"
                    type="date"
                    value={form.date_end ?? ""}
                    onChange={(e) => patch("date_end", e.target.value || null)}
                  />
                </div>
              </div>
              <label className="flex items-start gap-3 text-sm leading-6">
                <input
                  className="mt-1.5 accent-primary"
                  type="checkbox"
                  checked={form.include_historical}
                  onChange={(e) => patch("include_historical", e.target.checked)}
                />
                <span>
                  Include older footage indexed after this rule was created
                  <span className="block text-xs text-muted-foreground">
                    Useful for uploaded archive recordings. Existing published videos are not
                    backfilled.
                  </span>
                </span>
              </label>
              <label className="flex items-start gap-3 text-sm leading-6">
                <input
                  className="mt-1.5 accent-primary"
                  type="checkbox"
                  checked={form.email_enabled}
                  onChange={(e) => patch("email_enabled", e.target.checked)}
                />
                <span>
                  Also send email to my account address
                  <span className="block text-xs text-muted-foreground">
                    In-app notifications are always saved.
                    {!data?.email_enabled && " Email delivery waits for SMTP to be enabled."}
                  </span>
                </span>
              </label>
              <label className="flex items-center gap-3 text-sm">
                <input
                  className="accent-primary"
                  type="checkbox"
                  checked={form.enabled}
                  onChange={(e) => patch("enabled", e.target.checked)}
                />
                Enable this rule
              </label>
            </fieldset>
          </div>
          <div className="flex justify-end gap-3 border-t px-5 py-4">
            <Button
              type="button"
              variant="outline"
              disabled={busy}
              onClick={() => setEditing(null)}
            >
              Cancel
            </Button>
            <Button type="submit" disabled={busy || !form.camera_id || !form.weekdays.length}>
              {busy ? "Saving…" : "Save rule"}
            </Button>
          </div>
        </form>
      ) : (
        !error && (
          <section className="panel">
            <div className="panel-header flex items-center justify-between gap-3">
              <div>
                <h2 className="panel-title">Saved rules</h2>
                <p className="panel-description">
                  Rules apply only to your account and selected camera.
                </p>
              </div>
              <Button
                variant="ghost"
                size="icon"
                aria-label="Refresh watch rules"
                onClick={() => void load()}
              >
                <RefreshCw className="size-4" />
              </Button>
            </div>
            {!data ? (
              <p role="status" className="p-6 text-sm text-muted-foreground">
                Loading watch rules…
              </p>
            ) : !data.items.length ? (
              <EmptyState
                title="No watch rules yet"
                description="Create a condition to check when new recordings become searchable."
              />
            ) : (
              <ul className="divide-y">
                {data.items.map((item) => (
                  <li
                    key={item.rule_id}
                    className="flex flex-col gap-4 p-5 sm:flex-row sm:items-start sm:justify-between"
                  >
                    <div className="min-w-0 space-y-2">
                      <div className="flex flex-wrap items-center gap-2">
                        <h3 className="text-sm font-semibold">{item.name}</h3>
                        <span className={`status-pill ${item.enabled ? "status-pill-active" : ""}`}>
                          {item.enabled ? "Enabled" : "Paused"}
                        </span>
                      </div>
                      <p className="text-sm text-muted-foreground">
                        {cameras.find((c) => c.camera_id === item.camera_id)?.name ?? "Camera"} ·{" "}
                        {item.kind === "event"
                          ? item.event_type?.replaceAll("_", " ")
                          : item.description}
                      </p>
                      <p className="text-xs text-muted-foreground">
                        {item.daily_start ? `${item.daily_start}–${item.daily_end}` : "All day"} ·{" "}
                        {item.timezone} · {item.email_enabled ? "In app + email" : "In app"}
                      </p>
                      <p className="text-xs text-muted-foreground">
                        {item.last_evaluation
                          ? `Latest check: ${item.last_evaluation.status} · ${item.last_evaluation.matches} matches`
                          : "Waiting for a new matching publication"}
                      </p>
                      {item.last_evaluation?.error && (
                        <p className="max-w-prose text-xs text-destructive">
                          {item.last_evaluation.error}
                        </p>
                      )}
                    </div>
                    <div className="flex shrink-0 flex-wrap gap-1">
                      <Button
                        variant="ghost"
                        size="icon"
                        aria-label={`Edit ${item.name}`}
                        disabled={busy}
                        onClick={() => edit(item)}
                      >
                        <Pencil className="size-4" />
                      </Button>
                      <Button
                        variant="ghost"
                        size="icon"
                        disabled={busy}
                        aria-label={`${item.enabled ? "Pause" : "Enable"} ${item.name}`}
                        onClick={() =>
                          void action(() => watches.toggle(item), "Rule status updated.")
                        }
                      >
                        {item.enabled ? <Pause className="size-4" /> : <Play className="size-4" />}
                      </Button>
                      {item.last_evaluation?.status === "failed" && (
                        <Button
                          variant="outline"
                          size="sm"
                          disabled={busy}
                          onClick={() =>
                            void action(
                              () => watches.retry(item.rule_id),
                              "Evaluation retry requested.",
                            )
                          }
                        >
                          Retry
                        </Button>
                      )}
                      <Button
                        variant="ghost"
                        size="icon"
                        disabled={busy}
                        aria-label={`Delete ${item.name}`}
                        onClick={() => setDeleting(item)}
                      >
                        <Trash2 className="size-4" />
                      </Button>
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </section>
        )
      )}
      <AlertDialog
        open={!!deleting}
        onOpenChange={(open) => {
          if (!open && !busy) setDeleting(null);
        }}
      >
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Delete this watch rule?</AlertDialogTitle>
            <AlertDialogDescription>
              This removes the rule, its evaluation history and its notifications. Recordings remain
              in the library.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel disabled={busy}>Cancel</AlertDialogCancel>
            <Button
              variant="destructive"
              disabled={busy}
              onClick={() =>
                deleting &&
                void action(() => watches.remove(deleting.rule_id), "Watch rule deleted.")
              }
            >
              Delete rule
            </Button>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}
