"use client";

import Link from "next/link";
import { ChevronDown, LogOut, Settings2 } from "lucide-react";
import { useAuth } from "@/components/auth-provider";
import {
  DropdownMenu,
  DropdownMenuTrigger,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
} from "@/components/ui/dropdown-menu";
import { roleLabels, type User } from "@/lib/types";

export function AccountMenu({ user }: { user: User }) {
  const { signOut } = useAuth();
  const initials = user.display_name
    .trim()
    .split(/\s+/)
    .slice(0, 2)
    .map((part) => Array.from(part)[0])
    .join("")
    .toUpperCase();
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <button
          type="button"
          aria-label="Open account menu"
          className="group flex min-h-11 shrink-0 items-center gap-2.5 rounded-full p-1 pr-1.5 transition-colors hover:bg-muted data-[state=open]:bg-muted"
        >
          <span
            className="grid size-9 shrink-0 place-items-center rounded-full border border-primary/10 bg-sage text-xs font-semibold text-sage-foreground"
            aria-hidden="true"
          >
            {initials}
          </span>
          <span className="hidden max-w-32 text-left xl:block">
            <span className="block truncate text-xs font-semibold">{user.display_name}</span>
            <span className="mt-0.5 block text-[10px] text-muted-foreground">
              {roleLabels[user.role]}
            </span>
          </span>
          <ChevronDown
            className="hidden size-3.5 text-muted-foreground sm:block"
            aria-hidden="true"
          />
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent
        align="end"
        className="w-72 max-w-[calc(100vw-1.5rem)] max-h-[var(--radix-dropdown-menu-content-available-height)]"
      >
        <DropdownMenuLabel className="py-3">
          <span className="block break-words text-sm font-semibold">{user.display_name}</span>
          <span className="mt-1 block break-words text-xs font-normal text-muted-foreground">
            {user.email}
          </span>
          <span className="mt-2 inline-flex rounded-full bg-sage px-2 py-1 text-[10px] font-medium text-sage-foreground">
            {roleLabels[user.role]}
          </span>
        </DropdownMenuLabel>
        <DropdownMenuSeparator />
        <DropdownMenuItem asChild>
          <Link href="/account">
            <Settings2 aria-hidden="true" />
            Account settings
          </Link>
        </DropdownMenuItem>
        <DropdownMenuSeparator />
        <DropdownMenuItem
          onSelect={() => signOut()}
          className="text-destructive focus:bg-destructive/5 focus:text-destructive"
        >
          <LogOut aria-hidden="true" />
          Sign out
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
