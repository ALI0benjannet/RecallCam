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
  onSignOut,
  collapsed = false,
}: {
  user: User;
  pathname: string;
  navigate: () => void;
  onSignOut: () => void;
  collapsed?: boolean;
}) {
  return (
    <div className="flex h-full min-h-0 flex-col">
      <div
        className={cn(
          "flex h-[100px] shrink-0 items-center",
          collapsed ? "justify-center" : "px-6",
        )}
      >
        <Link
          href="/"
          onClick={navigate}
          aria-label="RecallCam overview"
          title={collapsed ? "RecallCam overview" : undefined}
          className="rounded-lg focus-visible:outline-sidebar-foreground"
        >
          <Brand light compact iconOnly={collapsed} />
        </Link>
      </div>
      <nav
        aria-label="Main navigation"
        className={cn(
          "min-h-0 flex-1 overflow-y-auto pb-6",
          collapsed ? "space-y-3 px-3" : "space-y-7 px-4",
        )}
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
              <p
                className={cn(
                  "text-[11px] font-medium text-sidebar-muted",
                  collapsed ? "sr-only" : "mb-2.5 px-3",
                )}
              >
                {group}
              </p>
              <div className={cn(collapsed ? "space-y-1.5" : "space-y-1")}>
                {items.map((item) => {
                  const current = isCurrentRoute(pathname, item.href);
                  return (
                    <Link
                      key={item.href}
                      href={item.href}
                      onClick={navigate}
                      aria-current={current ? "page" : undefined}
                      aria-label={collapsed ? item.label : undefined}
                      title={collapsed ? item.label : undefined}
                      className={cn(
                        "group flex min-h-11 items-center rounded-lg text-[13px] font-medium transition-colors duration-150 focus-visible:outline-sidebar-foreground motion-reduce:transition-none",
                        collapsed ? "mx-auto size-11 justify-center px-0" : "gap-3 px-3",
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
                      {!collapsed && <span className="min-w-0 flex-1">{item.label}</span>}
                      {!collapsed && current && (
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
      <div
        className={cn(
          "shrink-0 border-t border-sidebar-foreground/10 pb-4 pt-4",
          collapsed ? "px-3" : "px-4",
        )}
      >
        {!collapsed && (
          <div className="px-3 pb-4">
            <p className="text-[11px] font-medium text-sidebar-foreground">
              Evidence starts with context.
            </p>
            <p className="mt-1.5 text-[11px] leading-5 text-sidebar-muted">
              Keep each camera’s location and recording timezone accurate.
            </p>
          </div>
        )}
        <div
          className={cn(
            "flex items-center gap-1 rounded-lg bg-sidebar-foreground/5 p-1",
            collapsed && "flex-col",
          )}
        >
          <Link
            href="/account"
            onClick={navigate}
            aria-current={pathname === "/account" ? "page" : undefined}
            aria-label={collapsed ? "Account settings" : undefined}
            title={collapsed ? "Account settings" : undefined}
            className={cn(
              "group flex min-h-10 min-w-0 items-center rounded-md text-xs text-sidebar-foreground/90 transition-colors hover:bg-sidebar-foreground/8 focus-visible:outline-sidebar-foreground",
              collapsed ? "size-10 justify-center p-0" : "flex-1 gap-2.5 px-2",
              pathname === "/account" && "bg-sidebar-foreground/10",
            )}
          >
            <Settings2 className="size-4 shrink-0 text-sidebar-muted" aria-hidden="true" />
            {!collapsed && (
              <>
                Account settings
                <ArrowUpRight className="ml-auto size-3.5 text-sidebar-muted" aria-hidden="true" />
              </>
            )}
          </Link>
          <button
            type="button"
            onClick={onSignOut}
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
