import type { ReactNode } from "react";

/** Keep live and stored investigations on the same conversation/evidence geometry. */
export function InvestigationWorkspace({
  children,
  additional,
}: {
  children: ReactNode;
  additional: ReactNode;
}) {
  return (
    <>
      <div className="grid items-start gap-5 xl:grid-cols-[minmax(0,1fr)_320px] 2xl:grid-cols-[minmax(0,1fr)_360px]">
        {children}
      </div>
      {additional}
    </>
  );
}

export function InvestigationConversation({
  children,
  label,
}: {
  children: ReactNode;
  label: string;
}) {
  return (
    <section
      aria-label={label}
      className="panel relative flex h-[calc(100dvh-12rem)] min-h-[34rem] min-w-0 flex-col overflow-hidden"
    >
      {children}
    </section>
  );
}
