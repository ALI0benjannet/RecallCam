"use client";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { ShieldCheck } from "lucide-react";
import { useAuth } from "@/components/auth-provider";
import { Brand } from "@/components/brand";
import { AppSidebar } from "@/components/layout/app-sidebar";
import { AppHeader } from "@/components/layout/app-header";
import { routeContext } from "@/components/layout/navigation";
import { SignOutDialog } from "@/components/layout/sign-out-dialog";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Dialog, DialogContent, DialogTitle } from "@/components/ui/dialog";
import { LoadError } from "@/components/feedback";
import { cn } from "@/lib/utils";

const SIDEBAR_PREFERENCE = "recallcam.sidebar.collapsed";

export function AppShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const router = useRouter();
  const { user, loading, error, retry, signOut } = useAuth();
  const [mobileOpen, setMobileOpen] = useState(false);
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false);
  const [sidebarMounted, setSidebarMounted] = useState(false);
  const [signOutOpen, setSignOutOpen] = useState(false);
  const navigationToggle = useRef<HTMLButtonElement>(null);
  const loginPage = pathname === "/login";
  useEffect(() => {
    setMobileOpen(false);
  }, [pathname]);
  useEffect(() => {
    try {
      setSidebarCollapsed(window.localStorage.getItem(SIDEBAR_PREFERENCE) === "1");
    } catch {
      // Browser storage is unavailable: keep the expanded sidebar.
    }
    const frame = window.requestAnimationFrame(() => setSidebarMounted(true));
    return () => window.cancelAnimationFrame(frame);
  }, []);
  useEffect(() => {
    if (!user) setSignOutOpen(false);
  }, [user]);
  useEffect(() => {
    const desktop = window.matchMedia("(min-width: 1024px)");
    const closeOnDesktop = () => {
      if (desktop.matches) setMobileOpen(false);
    };
    desktop.addEventListener("change", closeOnDesktop);
    return () => desktop.removeEventListener("change", closeOnDesktop);
  }, []);
  useEffect(() => {
    if (!loading && !user && !error && !loginPage) router.replace("/login");
  }, [loading, user, error, loginPage, router]);
  if (loginPage) return <>{children}</>;
  if (loading)
    return (
      <div className="grid min-h-screen place-items-center">
        <div role="status">
          <Brand />
          <p className="mt-5 text-center text-xs text-muted-foreground">Opening your workspace…</p>
        </div>
      </div>
    );
  if (error && !user)
    return (
      <main className="mx-auto max-w-xl px-6 py-24">
        <LoadError message={error} retry={retry} />
        <Button className="mx-auto mt-2 block" variant="ghost" onClick={() => signOut()}>
          Return to sign in
        </Button>
      </main>
    );
  if (!user) return null;
  const { required } = routeContext(pathname);
  const forbidden = required && !user.permissions.includes(required);
  const requestSignOut = () => setSignOutOpen(true);
  const toggleSidebar = () => {
    const collapsed = !sidebarCollapsed;
    setSidebarCollapsed(collapsed);
    try {
      window.localStorage.setItem(SIDEBAR_PREFERENCE, collapsed ? "1" : "0");
    } catch {
      // Keep the chosen state for this visit when browser storage is unavailable.
    }
  };
  return (
    <div className="min-h-screen">
      <aside
        id="app-sidebar"
        className={cn(
          "fixed inset-y-0 left-0 z-30 hidden flex-col overflow-hidden bg-sidebar lg:flex",
          sidebarMounted &&
            "transition-[width] duration-200 ease-out motion-reduce:transition-none",
          sidebarCollapsed ? "w-[76px]" : "w-[252px]",
        )}
      >
        <AppSidebar
          user={user}
          pathname={pathname}
          navigate={() => setMobileOpen(false)}
          onSignOut={requestSignOut}
          collapsed={sidebarCollapsed}
        />
      </aside>
      <Dialog open={mobileOpen} onOpenChange={setMobileOpen}>
        <DialogContent
          onCloseAutoFocus={(event) => {
            event.preventDefault();
            navigationToggle.current?.focus();
          }}
          aria-describedby={undefined}
          className="inset-y-0 left-0 top-0 flex h-dvh max-h-none w-[min(310px,90vw)] max-w-none translate-x-0 translate-y-0 flex-col gap-0 overflow-hidden rounded-none border-0 bg-sidebar p-0 text-sidebar-foreground sm:max-w-none data-[state=open]:slide-in-from-left data-[state=closed]:slide-out-to-left data-[state=open]:zoom-in-100 data-[state=closed]:zoom-out-100 motion-reduce:animate-none [&>button]:right-4 [&>button]:top-5 [&>button]:grid [&>button]:size-9 [&>button]:place-items-center [&>button]:rounded-lg [&>button]:text-sidebar-foreground [&>button]:opacity-100 [&>button]:hover:bg-sidebar-foreground/10 [&>button]:focus-visible:outline-sidebar-foreground"
        >
          <DialogTitle className="sr-only">Workspace navigation</DialogTitle>
          <AppSidebar
            user={user}
            pathname={pathname}
            navigate={() => setMobileOpen(false)}
            onSignOut={requestSignOut}
          />
        </DialogContent>
      </Dialog>
      <div
        className={cn(
          "flex min-h-screen min-w-0 flex-col",
          sidebarMounted &&
            "transition-[margin-left] duration-200 ease-out motion-reduce:transition-none",
          sidebarCollapsed ? "lg:ml-[76px]" : "lg:ml-[252px]",
        )}
      >
        <AppHeader
          user={user}
          pathname={pathname}
          mobileOpen={mobileOpen}
          openNavigation={() => setMobileOpen(true)}
          navigationToggle={navigationToggle}
          sidebarCollapsed={sidebarCollapsed}
          toggleSidebar={toggleSidebar}
          onSignOut={requestSignOut}
        />
        <main
          id="main-content"
          className="mx-auto w-full max-w-[1540px] flex-1 px-5 py-8 sm:px-8 xl:px-10 xl:py-10"
        >
          {forbidden ? (
            <div className="panel mx-auto max-w-xl p-8 sm:mt-12 sm:p-12">
              <ShieldCheck className="mb-6 size-9 text-primary" />
              <Badge variant="secondary" className="mb-5">
                Permission required
              </Badge>
              <h1 className="page-title">Access restricted</h1>
              <p className="page-description">
                Your role does not include this feature. Contact your administrator if you need
                access.
              </p>
              <Button asChild className="mt-7">
                <Link href="/">Back to overview</Link>
              </Button>
            </div>
          ) : (
            children
          )}
        </main>
        <footer className="mx-5 flex flex-wrap items-center justify-between gap-2 border-t py-5 text-[10px] text-muted-foreground sm:mx-8 xl:mx-10">
          <p>
            <span className="font-semibold text-foreground">RecallCam</span> · Video search &
            investigation
          </p>
          <p>Context. Clarity. Evidence.</p>
        </footer>
      </div>
      <SignOutDialog
        open={signOutOpen}
        onOpenChange={setSignOutOpen}
        onConfirm={() => {
          setSignOutOpen(false);
          signOut();
        }}
      />
    </div>
  );
}
