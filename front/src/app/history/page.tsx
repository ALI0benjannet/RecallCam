"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { Search } from "lucide-react";
import { useAuth } from "@/components/auth-provider";
import {
  EmptyState,
  formatDate,
  LoadError,
  LoadingRows,
  notifyError,
  PageHeading,
  Pagination,
} from "@/components/feedback";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { errorMessage } from "@/lib/api-client";
import { questions, statusLabels, type QuestionSummary } from "@/lib/investigation";
import type { Page } from "@/lib/types";
import { cn } from "@/lib/utils";

export default function HistoryPage() {
  const { user } = useAuth();
  const userId = user?.user_id;
  const canAudit = !!user?.permissions.includes("audit:read");
  const [scope, setScope] = useState("mine");
  const [draft, setDraft] = useState("");
  const [search, setSearch] = useState("");
  const [page, setPage] = useState(1);
  const [revision, setRevision] = useState(0);
  const [data, setData] = useState<Page<QuestionSummary> | null>(null);
  const [busy, setBusy] = useState(true);
  const [error, setError] = useState("");
  const everyone = scope === "everyone";

  useEffect(() => {
    if (!userId) return;
    let current = true;
    setBusy(true);
    setError("");
    questions(new URLSearchParams({ scope, search, page: String(page), page_size: "20" }))
      .then((result) => {
        if (current) setData(result);
      })
      .catch((reason: unknown) => {
        if (!current) return;
        setError(errorMessage(reason));
        notifyError(reason);
      })
      .finally(() => {
        if (current) setBusy(false);
      });
    return () => {
      current = false;
    };
  }, [userId, scope, search, page, revision]);

  return (
    <>
      <PageHeading
        title="Question history"
        description={
          canAudit
            ? "Review who asked what, why, and which clips were returned."
            : "Open your earlier questions with their answers and clips."
        }
      />
      <section aria-label="Questions" className="table-shell">
        <div className="list-toolbar">
          <form
            className="flex w-full max-w-md gap-2"
            onSubmit={(event) => {
              event.preventDefault();
              setSearch(draft.trim());
              setPage(1);
            }}
          >
            <div className="relative flex-1">
              <Search className="pointer-events-none absolute left-3 top-3 size-4 text-muted-foreground" />
              <Input
                aria-label="Search questions"
                placeholder={everyone ? "Search questions, reasons or people" : "Search questions"}
                value={draft}
                maxLength={200}
                onChange={(event) => setDraft(event.target.value)}
                className="bg-muted/45 pl-9"
              />
            </div>
            <Button variant="outline" type="submit">
              Search
            </Button>
          </form>
          {canAudit && (
            <Select
              value={scope}
              onValueChange={(value) => {
                setScope(value);
                setPage(1);
              }}
            >
              <SelectTrigger aria-label="Whose questions" className="w-full sm:w-44">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="mine">My questions</SelectItem>
                <SelectItem value="everyone">Everyone</SelectItem>
              </SelectContent>
            </Select>
          )}
        </div>
        {busy ? (
          <LoadingRows label="Loading questions" />
        ) : error ? (
          <LoadError message={error} retry={() => setRevision((n) => n + 1)} />
        ) : !data?.items.length ? (
          <EmptyState
            title="No questions found"
            description={
              search
                ? "Try other words."
                : "Each question asked on the Investigate page is kept here with its answer."
            }
            action={
              search ? undefined : (
                <Button asChild variant="outline">
                  <Link href="/chat">Go to Investigate</Link>
                </Button>
              )
            }
          />
        ) : (
          <>
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead className="pl-5">Question</TableHead>
                  {everyone && <TableHead>Asked by</TableHead>}
                  <TableHead>Result</TableHead>
                  <TableHead className="text-right">Clips</TableHead>
                  <TableHead className="pr-5 text-right">Time</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {data.items.map((item) => (
                  <TableRow key={item.query_id}>
                    <TableCell className="min-w-64 max-w-md whitespace-normal py-4 pl-5">
                      <Link
                        href={`/history/${item.query_id}`}
                        dir="auto"
                        className="line-clamp-2 text-[13px] font-semibold hover:text-primary hover:underline"
                      >
                        {item.question}
                      </Link>
                      <p dir="auto" className="mt-1 line-clamp-1 text-xs text-muted-foreground">
                        {item.purpose}
                      </p>
                    </TableCell>
                    {everyone && <TableCell className="text-xs">{item.user_name}</TableCell>}
                    <TableCell>
                      <span
                        className={cn(
                          "status-pill",
                          item.status === "ANSWERED" && "status-pill-active",
                        )}
                      >
                        {statusLabels[item.status]}
                      </span>
                    </TableCell>
                    <TableCell className="text-right text-xs tabular-nums">
                      {item.clip_count}
                    </TableCell>
                    <TableCell className="whitespace-nowrap pr-5 text-right text-xs tabular-nums text-muted-foreground">
                      {formatDate(item.asked_at)}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
            <Pagination page={page} pageSize={20} total={data.total} onPage={setPage} />
          </>
        )}
      </section>
    </>
  );
}
