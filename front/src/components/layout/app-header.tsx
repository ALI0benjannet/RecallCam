"use client";

import Link from "next/link";
import { ChevronRight, Menu, PanelLeftClose, PanelLeftOpen } from "lucide-react";
import type { RefObject } from "react";
import { NotificationMenu } from "@/components/notification-menu";
import { AccountMenu } from "@/components/layout/account-menu";
import { routeContext } from "@/components/layout/navigation";
import { ServiceStatus } from "@/components/service-status";
import { Button } from "@/components/ui/button";
import type { User } from "@/lib/types";

export function AppHeader({
  user,
  pathname,
  mobileOpen,
  openNavigation,
  navigationToggle,
  sidebarCollapsed,
  toggleSidebar,
  onSignOut,
}: {
  user: User;
  pathname: string;
  mobileOpen: boolean;
  openNavigation: () => void;
  navigationToggle: RefObject<HTMLButtonElement | null>;
  sidebarCollapsed: boolean;
  toggleSidebar: () => void;
  onSignOut: () => void;
}) {
  const { section, detail, label } = routeContext(pathname);
  return (
    <header className="flex min-h-[76px] shrink-0 items-center justify-between gap-3 border-b bg-card px-5 sm:min-h-[82px] sm:px-8 xl:px-10">
      <div className="flex min-w-0 items-center gap-2.5 sm:gap-3">
        <Button
          variant="ghost"
          size="icon-lg"
          className="-ml-2 hidden shrink-0 lg:inline-flex"
          aria-label={sidebarCollapsed ? "Expand sidebar" : "Collapse sidebar"}
          title={sidebarCollapsed ? "Expand sidebar" : "Collapse sidebar"}
          aria-expanded={!sidebarCollapsed}
          aria-controls="app-sidebar"
          onClick={toggleSidebar}
        >
          {sidebarCollapsed ? (
            <PanelLeftOpen className="size-5" aria-hidden="true" />
          ) : (
            <PanelLeftClose className="size-5" aria-hidden="true" />
          )}
        </Button>
        <Button
          variant="ghost"
          size="icon-lg"
          className="-ml-2 shrink-0 lg:hidden"
          ref={navigationToggle}
          aria-label="Open navigation"
          aria-expanded={mobileOpen}
          aria-haspopup="dialog"
          onClick={openNavigation}
        >
          <Menu className="size-5" aria-hidden="true" />
        </Button>
        <nav aria-label="Breadcrumb" className="min-w-0 text-xs">
          <ol className="flex min-w-0 items-center gap-2">
            <li className="hidden shrink-0 items-center gap-2 sm:flex">
              <Link href="/" className="text-muted-foreground transition-colors hover:text-primary">
                Workspace
              </Link>
              <ChevronRight className="size-3.5 text-muted-foreground/60" aria-hidden="true" />
            </li>
            {detail && section && (
              <li className="hidden min-w-0 items-center gap-2 md:flex">
                <Link
                  href={section.href}
                  className="truncate text-muted-foreground transition-colors hover:text-primary"
                >
                  {label}
                </Link>
                <ChevronRight
                  className="size-3.5 shrink-0 text-muted-foreground/60"
                  aria-hidden="true"
                />
              </li>
            )}
            <li aria-current="page" className="min-w-0 truncate font-semibold text-foreground">
              {detail ?? label}
            </li>
          </ol>
        </nav>
      </div>
      <div className="flex shrink-0 items-center gap-2 sm:gap-4">
        <ServiceStatus />
        {user.permissions.includes("standing_queries:manage") && (
          <NotificationMenu key={user.user_id} />
        )}
        <div className="hidden h-6 w-px bg-border sm:block" aria-hidden="true" />
        <AccountMenu user={user} onSignOut={onSignOut} />
      </div>
    </header>
  );
}
