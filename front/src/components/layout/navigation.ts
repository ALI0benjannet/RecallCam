import {
  Activity,
  Archive,
  Bell,
  ScanSearch,
  Camera,
  FileClock,
  FileVideo,
  History,
  LayoutDashboard,
  ListOrdered,
  MessageSquare,
  Settings2,
  Upload,
  Users,
  type LucideIcon,
} from "lucide-react";

export type NavigationItem = {
  href: string;
  label: string;
  icon: LucideIcon;
  group: "Workspace" | "Management";
  permission?: string;
};

export const navigation: NavigationItem[] = [
  { href: "/", label: "Overview", icon: LayoutDashboard, group: "Workspace" },
  { href: "/cameras", label: "Cameras", icon: Camera, group: "Workspace" },
  { href: "/library", label: "Recording library", icon: FileVideo, group: "Workspace" },
  {
    href: "/archive",
    label: "Camera archive",
    icon: Archive,
    group: "Workspace",
    permission: "footage:read",
  },
  { href: "/chat", label: "Investigate", icon: MessageSquare, group: "Workspace" },
  {
    href: "/watch-rules",
    label: "Watch rules",
    icon: ScanSearch,
    group: "Workspace",
    permission: "standing_queries:manage",
  },
  {
    href: "/notifications",
    label: "Notifications",
    icon: Bell,
    group: "Workspace",
    permission: "standing_queries:manage",
  },
  { href: "/history", label: "Question history", icon: History, group: "Workspace" },
  {
    href: "/upload",
    label: "Upload recordings",
    icon: Upload,
    group: "Management",
    permission: "videos:manage",
  },
  {
    href: "/queue",
    label: "Processing queue",
    icon: ListOrdered,
    group: "Management",
    permission: "jobs:manage",
  },
  {
    href: "/system-health",
    label: "System health",
    icon: Activity,
    group: "Management",
    permission: "models:manage",
  },
  {
    href: "/admin/users",
    label: "Users & access",
    icon: Users,
    group: "Management",
    permission: "users:manage",
  },
  {
    href: "/retention",
    label: "Recording retention",
    icon: Settings2,
    group: "Management",
    permission: "retention:manage",
  },
  {
    href: "/audit",
    label: "Audit log",
    icon: FileClock,
    group: "Management",
    permission: "audit:read",
  },
];

export function isCurrentRoute(pathname: string, href: string) {
  return pathname === href || (href !== "/" && pathname.startsWith(`${href}/`));
}

export function routeContext(pathname: string) {
  const section = navigation.find((item) => isCurrentRoute(pathname, item.href));
  const detail =
    section && pathname !== section.href
      ? section.href === "/library"
        ? "Recording details"
        : section.href === "/cameras"
          ? "Camera configuration"
          : section.href === "/history"
            ? "Question details"
            : "Details"
      : null;
  return {
    section,
    detail,
    label: section?.label ?? (pathname === "/account" ? "Your account" : "Workspace"),
    required: section?.permission ?? (pathname.startsWith("/admin") ? "users:manage" : null),
  };
}
