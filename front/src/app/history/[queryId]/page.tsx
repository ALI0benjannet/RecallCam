"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useState } from "react";
import { ArrowLeft } from "lucide-react";
import { useAuth } from "@/components/auth-provider";
import {
  formatDate,
  LoadError,
  LoadingRows,
  notifyError,
  PageHeading,
} from "@/components/feedback";
import { ConversationTurn } from "@/components/investigation/conversation-turn";
import {
  AdditionalEvidence,
  EvidencePanel,
  type ClipSelection,
} from "@/components/investigation/evidence-panel";
import {
  InvestigationConversation,
  InvestigationWorkspace,
} from "@/components/investigation/workspace";
import { useReviews } from "@/components/investigation/review";
import { errorMessage } from "@/lib/api-client";
import { allClips, statusLabels, storedQuestion, type QuestionDetail } from "@/lib/investigation";

function StoredQuestion({ detail }: { detail: QuestionDetail }) {
  const id = detail.query_id;
  const [selection, setSelection] = useState<ClipSelection | null>(null);
  const reviewOf = useReviews({ [id]: detail.feedback });
  const result = detail.outcome?.type === "answer" ? detail.outcome : null;
  const review = result ? reviewOf(id) : undefined;
  const hasEvidence = !!result && allClips(result.answer).length > 0;
  const selectClip = (clipId: string, time?: number) =>
    setSelection((previous) => ({
      turnId: id,
      clipId,
      time,
      request: (previous?.request ?? 0) + 1,
    }));
  const facts = [
    ["Asked by", detail.user_name],
    ["Time", formatDate(detail.asked_at)],
    ["Reason", detail.purpose],
    ["Result", statusLabels[detail.status]],
  ];
  return (
    <InvestigationWorkspace
      evidence={
        hasEvidence ? (
          <EvidencePanel
            turnId={id}
            answer={result?.answer ?? null}
            recordings={result?.recordings ?? {}}
            selection={selection}
            sample={false}
            separateAdditional
            stored
            review={review}
            onClip={selectClip}
          />
        ) : null
      }
      additional={
        hasEvidence ? (
          <AdditionalEvidence
            turnId={id}
            answer={result?.answer ?? null}
            recordings={result?.recordings ?? {}}
            selection={selection}
            stored
            onClip={selectClip}
          />
        ) : null
      }
    >
      <InvestigationConversation label="Question and answer">
        <div className="flex shrink-0 items-center justify-between gap-3 border-b px-5 py-3.5 sm:px-6">
          <h2 className="text-xs font-semibold">Saved conversation</h2>
          <span className="text-xs text-muted-foreground">{statusLabels[detail.status]}</span>
        </div>
        <div className="min-h-0 flex-1 divide-y overflow-y-auto overscroll-contain">
          <ConversationTurn
            turn={{
              id,
              question: detail.question,
              step: null,
              outcome: detail.outcome ?? {
                type: "error",
                message: "This question has no saved result. It may still be running.",
              },
            }}
            active
            selectedClip={selection?.clipId ?? null}
            onClip={selectClip}
            review={review}
            evidenceRemoved={detail.evidence_removed}
          />
          <dl className="grid gap-x-6 gap-y-4 px-5 py-5 sm:grid-cols-2 sm:px-6">
            {facts.map(([label, value]) => (
              <div key={label} className="min-w-0">
                <dt className="text-xs text-muted-foreground">{label}</dt>
                <dd dir="auto" className="mt-1 text-[13px] font-medium [overflow-wrap:anywhere]">
                  {value}
                </dd>
              </div>
            ))}
          </dl>
          {!!detail.tool_calls?.length && (
            <details className="px-5 py-5 sm:px-6">
              <summary className="cursor-pointer text-xs font-semibold text-primary">
                Search steps ({detail.tool_calls.length})
              </summary>
              <ol className="mt-4 space-y-4">
                {detail.tool_calls.map((call, index) => (
                  <li key={index} className="text-xs">
                    <p className="font-semibold">
                      {call.name.replaceAll("_", " ")}
                      <span className="ml-2 font-normal text-muted-foreground">
                        {call.outcome.replaceAll("_", " ")}
                        {call.count !== null && `, count ${call.count}`}
                        {call.evidence_ids.length > 0 && `, clips ${call.evidence_ids.join(", ")}`}
                      </span>
                    </p>
                    <code className="mt-1 block text-[11px] leading-5 text-muted-foreground [overflow-wrap:anywhere]">
                      {call.arguments}
                    </code>
                  </li>
                ))}
              </ol>
            </details>
          )}
        </div>
      </InvestigationConversation>
    </InvestigationWorkspace>
  );
}

export default function StoredQuestionPage() {
  const { queryId } = useParams<{ queryId: string }>();
  const { user } = useAuth();
  const userId = user?.user_id;
  const [detail, setDetail] = useState<QuestionDetail | null>(null);
  const [error, setError] = useState("");
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    if (!userId) return;
    let current = true;
    setError("");
    storedQuestion(queryId)
      .then((result) => {
        if (current) setDetail(result);
      })
      .catch((reason: unknown) => {
        if (!current) return;
        setError(errorMessage(reason));
        notifyError(reason);
      });
    return () => {
      current = false;
    };
  }, [userId, queryId, revision]);
  return (
    <>
      <Link href="/history" className="subtle-link mb-4">
        <ArrowLeft className="size-3.5" />
        Question history
      </Link>
      <PageHeading
        title="Past question"
        description="The answer as it was saved, with its clips."
      />
      {detail ? (
        <StoredQuestion key={detail.query_id} detail={detail} />
      ) : (
        <div className="panel">
          {error ? (
            <LoadError message={error} retry={() => setRevision((n) => n + 1)} />
          ) : (
            <LoadingRows label="Loading the question" />
          )}
        </div>
      )}
    </>
  );
}
