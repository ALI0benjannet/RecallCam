"use client";

import Link from "next/link";
import { ArrowUpRight, ChevronRight, LogOut, Settings2 } from "lucide-react";
import { Brand } from "@/components/brand";
import { isCurrentRoute, navigation } from "@/components/layout/navigation";
import type { User } from "@/lib/types";
import { cn } from "@/lib/utils";

export function AppSidebar({
  user,
  pathname,
  navigate,
  signOut,
}: {
  user: User;
  pathname: string;
  navigate: () => void;
  signOut: () => void;
}) {
  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex h-[100px] shrink-0 items-center px-6">
        <Link
          href="/"
          onClick={navigate}
          aria-label="RecallCam overview"
          className="rounded-lg focus-visible:outline-sidebar-foreground"
        >
          <Brand light compact />
        </Link>
      </div>
      <nav
        aria-label="Main navigation"
        className="min-h-0 flex-1 space-y-7 overflow-y-auto px-4 pb-6"
      >
        {(["Workspace", "Management"] as const).map((group) => {
          const items = navigation.filter(
            (item) =>
              item.group === group &&
              (!item.permission || user.permissions.includes(item.permission)),
          );
          if (!items.length) return null;
          return (
            <div key={group}>
              <p className="mb-2.5 px-3 text-[11px] font-medium text-sidebar-muted">{group}</p>
              <div className="space-y-1">
                {items.map((item) => {
                  const current = isCurrentRoute(pathname, item.href);
                  return (
                    <Link
                      key={item.href}
                      href={item.href}
                      onClick={navigate}
                      aria-current={current ? "page" : undefined}
                      className={cn(
                        "group flex min-h-11 items-center gap-3 rounded-lg px-3 text-[13px] font-medium transition-colors duration-150 focus-visible:outline-sidebar-foreground motion-reduce:transition-none",
                        current
                          ? "bg-sage font-semibold text-sidebar"
                          : "text-sidebar-foreground/85 hover:bg-sidebar-foreground/8 hover:text-sidebar-foreground",
                      )}
                    >
                      <item.icon
                        className={cn(
                          "size-[18px] shrink-0",
                          current
                            ? "text-primary"
                            : "text-sidebar-muted group-hover:text-sidebar-foreground",
                        )}
                        strokeWidth={1.75}
                        aria-hidden="true"
                      />
                      <span className="min-w-0 flex-1">{item.label}</span>
                      {current && (
                        <ChevronRight
                          className="size-3.5 shrink-0 text-primary"
                          aria-hidden="true"
                        />
                      )}
                    </Link>
                  );
                })}
              </div>
            </div>
          );
        })}
      </nav>
      <div className="shrink-0 border-t border-sidebar-foreground/10 px-4 pb-4 pt-4">
        <div className="px-3 pb-4">
          <p className="text-[11px] font-medium text-sidebar-foreground">
            Evidence starts with context.
          </p>
          <p className="mt-1.5 text-[11px] leading-5 text-sidebar-muted">
            Keep each camera’s location and recording timezone accurate.
          </p>
        </div>
        <div className="flex items-center gap-1 rounded-lg bg-sidebar-foreground/5 p-1">
          <Link
            href="/account"
            onClick={navigate}
            aria-current={pathname === "/account" ? "page" : undefined}
            className={cn(
              "group flex min-h-10 min-w-0 flex-1 items-center gap-2.5 rounded-md px-2 text-xs text-sidebar-foreground/90 transition-colors hover:bg-sidebar-foreground/8 focus-visible:outline-sidebar-foreground",
              pathname === "/account" && "bg-sidebar-foreground/10",
            )}
          >
            <Settings2 className="size-4 shrink-0 text-sidebar-muted" aria-hidden="true" />
            Account settings
            <ArrowUpRight className="ml-auto size-3.5 text-sidebar-muted" aria-hidden="true" />
          </Link>
          <button
            type="button"
            onClick={signOut}
            aria-label="Sign out"
            title="Sign out"
            className="grid size-10 shrink-0 place-items-center rounded-md text-sidebar-muted transition-colors hover:bg-sidebar-foreground/8 hover:text-sidebar-foreground focus-visible:outline-sidebar-foreground"
          >
            <LogOut className="size-4" aria-hidden="true" />
          </button>
        </div>
      </div>
    </div>
  );
}
