"use client";
import Link from "next/link";
import { useRef, useState } from "react";
import { ListPlus, LoaderCircle } from "lucide-react";
import { toast } from "sonner";
import { useAuth } from "@/components/auth-provider";
import { notifyError } from "@/components/feedback";
import { Button } from "@/components/ui/button";
import { api } from "@/lib/api-client";
import { indexingStatusLabels, type Video } from "@/lib/types";

export function IndexingStatus({ status }: { status: Video["indexing_status"] }) {
  return (
    <span
      className={`status-pill ${status === "succeeded" || status === "running" ? "status-pill-active" : status === "failed" ? "text-destructive" : ""}`}
    >
      <span className="status-dot" />
      {indexingStatusLabels[status]}
    </span>
  );
}

export function ProcessRecording({
  video,
  onRequested,
}: {
  video: Video;
  onRequested: () => void;
}) {
  const { user } = useAuth();
  const lock = useRef(false);
  const [busy, setBusy] = useState(false);
  const [requested, setRequested] = useState(false);
  if (!user?.permissions.includes("jobs:manage")) return null;
  const active =
    requested || ["pending_publication", "queued", "running"].includes(video.indexing_status);
  if (active || video.indexing_status === "failed")
    return (
      <Button asChild variant="outline" size="sm">
        <Link href="/queue">View queue</Link>
      </Button>
    );
  if (video.indexing_status === "succeeded") return null;
  async function enqueue() {
    if (lock.current) return;
    lock.current = true;
    setBusy(true);
    try {
      await api.processVideo(video.video_id);
      setRequested(true);
      toast.success("Recording added to the processing queue.");
      onRequested();
    } catch (error) {
      notifyError(error);
    } finally {
      lock.current = false;
      setBusy(false);
    }
  }
  return (
    <Button
      size="sm"
      variant="outline"
      disabled={busy || video.upload_state !== "ready" || video.metadata_state !== "ready"}
      onClick={() => void enqueue()}
      title="Explicitly add this recording to the processing queue"
    >
      {busy ? (
        <LoaderCircle className="size-3.5 animate-spin" />
      ) : (
        <ListPlus className="size-3.5" />
      )}
      {busy ? "Adding…" : "Process"}
    </Button>
  );
}
