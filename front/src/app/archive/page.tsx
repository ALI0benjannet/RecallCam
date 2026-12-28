"use client";

import { useAuth } from "@/components/auth-provider";
import {
  EmptyState,
  LoadError,
  LoadingRows,
  notifyError,
  PageHeading,
  Pagination,
} from "@/components/feedback";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { api, errorMessage } from "@/lib/api-client";
import { timeline } from "@/lib/archive";
import type { CameraDay, Page } from "@/lib/types";
import { ChevronDown, RefreshCw, Search } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { Coverage, DayViewer } from "./day-viewer";

const dayFormat = new Intl.DateTimeFormat("en-GB", {
  day: "numeric",
  month: "short",
  year: "numeric",
  timeZone: "UTC",
});

function duration(ms: number) {
  const seconds = Math.floor(ms / 1000);
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor(seconds / 60) % 60;
  if (hours) return hours + "h " + minutes + "m";
  if (minutes) return minutes + "m " + (seconds % 60) + "s";
  return seconds ? seconds + "s" : "<1s";
}

function DayRow({ day, open, toggle }: { day: CameraDay; open: boolean; toggle: () => void }) {
  const plan = useMemo(() => timeline(day), [day]);
  const count = plan.clips.length;
  const range = new Intl.DateTimeFormat("en-GB", {
    timeZone: day.timezone,
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hourCycle: "h23",
  });
  const time = (ms: number) => range.format(ms);
  const latest = plan.spans.at(-1)!.finish;
  const coverage = plan.recorded / (plan.until - plan.from);
  const coverageText =
    coverage < 0.001 ? "<0.1%" : coverage === 1 ? "100%" : Math.floor(coverage * 1000) / 10 + "%";
  const complete = plan.indexed === count;
  const status = complete
    ? "Indexed"
    : plan.active
      ? "Processing"
      : plan.failed
        ? "Needs review"
        : plan.indexed
          ? "Partly indexed"
          : "Stored";
  const panelId = day.camera_id + "-" + day.day + "-" + day.timezone.replaceAll("/", "-");
  return (
    <section className="min-w-0">
      <button
        type="button"
        className={
          "group grid w-full cursor-pointer grid-cols-[1fr_auto] items-center gap-x-6 gap-y-3 px-5 py-5 text-left transition-colors hover:bg-muted/50 focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-primary xl:grid-cols-[minmax(10rem,1fr)_minmax(12rem,1.4fr)_minmax(9rem,0.7fr)_auto] " +
          (open ? "bg-sage/50" : "")
        }
        aria-expanded={open}
        aria-controls={open ? panelId : undefined}
        onClick={toggle}
      >
        <span className="min-w-0">
          <span className="block truncate text-sm font-semibold">{day.camera_name}</span>
          <span className="mt-1 block text-xs text-muted-foreground">
            {dayFormat.format(Date.parse(day.day + "T00:00:00Z"))} · {day.timezone}
          </span>
        </span>
        <span className="col-span-2 row-start-2 grid gap-2 text-xs tabular-nums xl:col-span-1 xl:col-start-2 xl:row-start-1">
          <span className="flex flex-wrap justify-between gap-1">
            <span className="font-medium">
              {duration(plan.recorded)} recorded · {count} {count === 1 ? "clip" : "clips"}
            </span>
            <span className="text-muted-foreground">{coverageText} of day</span>
          </span>
          <Coverage plan={plan} />
          <span className="text-muted-foreground">
            {time(plan.spans[0].begin)} – {latest === plan.until ? "24:00:00" : time(latest)}
            {plan.spans.length > 1
              ? " · " + (plan.spans.length - 1) + (plan.spans.length === 2 ? " gap" : " gaps")
              : ""}
          </span>
        </span>
        <span className="col-span-2 flex flex-wrap items-center gap-2 text-xs xl:col-span-1 xl:block">
          <span
            className={
              "status-pill " +
              (plan.failed
                ? "text-destructive"
                : complete || plan.active
                  ? "status-pill-active"
                  : "")
            }
          >
            <span className="status-dot" />
            {status}
          </span>
          <span className="text-muted-foreground xl:mt-1.5 xl:block">
            {plan.indexed} of {count} {count === 1 ? "clip" : "clips"} indexed
            {plan.failed ? " · " + plan.failed + " failed" : ""}
          </span>
        </span>
        <span className="col-start-2 row-start-1 flex items-center gap-2 text-xs font-semibold text-primary xl:col-start-4">
          {open ? "Close day" : "View day"}{" "}
          <ChevronDown className={"size-4 transition-transform " + (open ? "rotate-180" : "")} />
        </span>
      </button>
      {open && (
        <div id={panelId}>
          <DayViewer plan={plan} zone={day.timezone} name={day.camera_name} />
        </div>
      )}
    </section>
  );
}

export default function ArchivePage() {
  const { user } = useAuth();
  const [search, setSearch] = useState("");
  const [date, setDate] = useState("");
  const [page, setPage] = useState(1);
  const [revision, setRevision] = useState(0);
  const [expanded, setExpanded] = useState("");
  const [data, setData] = useState<Page<CameraDay> | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(true);
  const [stale, setStale] = useState(false);
  function refresh() {
    setRevision((n) => n + 1);
  }
  useEffect(() => {
    if (!user) return;
    const controller = new AbortController();
    let warned = false;
    let timer: ReturnType<typeof setTimeout>;
    const params = new URLSearchParams({
      page: String(page),
      page_size: "6",
      search: search.trim(),
    });
    if (date) params.set("day", date);
    setBusy(true);
    setError("");
    setStale(false);
    async function load(initial: boolean) {
      try {
        const result = await api.cameraArchive(params, controller.signal);
        if (controller.signal.aborted) return;
        const last = Math.max(1, Math.ceil(result.total / result.page_size));
        if (page > last) {
          setPage(last);
          return;
        }
        warned = false;
        setData(result);
        setStale(false);
        setError("");
      } catch (err) {
        if (controller.signal.aborted) return;
        if (initial) {
          setError(errorMessage(err));
          notifyError(err);
        } else if (!warned) {
          warned = true;
          setStale(true);
          notifyError(err);
        }
      } finally {
        if (!controller.signal.aborted) {
          setBusy(false);
          timer = setTimeout(() => void load(false), 30000);
        }
      }
    }
    const debounce = setTimeout(() => void load(true), 250);
    return () => {
      clearTimeout(debounce);
      clearTimeout(timer);
      controller.abort();
    };
  }, [user, search, date, page, revision]);
  function reset() {
    setExpanded("");
    setPage(1);
  }
  return (
    <>
      <PageHeading
        title="Camera archive"
        description="Browse recordings by camera and local date. The archive refreshes every 30 seconds."
        action={
          <Button variant="outline" disabled={busy} onClick={refresh}>
            <RefreshCw className={busy ? "animate-spin motion-reduce:animate-none" : ""} />
            Refresh
          </Button>
        }
      />
      <section className="table-shell">
        <div className="flex flex-wrap items-end gap-3 border-b p-5">
          <label className="relative min-w-0 grow text-xs font-medium">
            Camera
            <Search className="pointer-events-none absolute bottom-3 left-3 size-4 text-muted-foreground" />
            <Input
              type="search"
              maxLength={200}
              placeholder="Search cameras"
              className="mt-2 pl-9"
              value={search}
              onChange={(event) => {
                setSearch(event.target.value);
                reset();
              }}
            />
          </label>
          <label className="min-w-0 grow text-xs font-medium sm:grow-0">
            Camera date
            <Input
              type="date"
              className="mt-2 w-full sm:w-48"
              value={date}
              onChange={(event) => {
                setDate(event.target.value);
                reset();
              }}
            />
          </label>
          {(date || search) && (
            <Button
              variant="ghost"
              onClick={() => {
                setSearch("");
                setDate("");
                reset();
              }}
            >
              Clear filters
            </Button>
          )}
        </div>
        {stale && (
          <p role="alert" className="border-b p-4 text-sm text-destructive">
            Refresh interrupted. Showing the last available camera days.
          </p>
        )}
        {busy ? (
          <LoadingRows label="Loading camera days" />
        ) : error ? (
          <LoadError message={error} retry={refresh} />
        ) : !data?.items.length ? (
          <EmptyState
            title={date || search ? "No matching camera days" : "No camera clips yet"}
            description={
              date || search
                ? "Clear the filters to see other recordings."
                : "Start the camera simulator and let the first clip finish uploading. Manual uploads appear in the Recording library."
            }
          />
        ) : (
          <>
            <div className="divide-y">
              {data.items.map((day) => {
                const id = [day.camera_id, day.day, day.timezone].join("/");
                return (
                  <DayRow
                    day={day}
                    key={id}
                    open={expanded === id}
                    toggle={() => setExpanded(expanded === id ? "" : id)}
                  />
                );
              })}
            </div>
            <Pagination
              page={data.page}
              pageSize={data.page_size}
              total={data.total}
              onPage={(n) => {
                setExpanded("");
                setPage(n);
              }}
            />
          </>
        )}
      </section>
    </>
  );
}
