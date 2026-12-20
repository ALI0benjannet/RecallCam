# UI01 shared layout refinement

Owner: Mohamed Elgheith. Mode: **Operate**. Scope is the shared shell only: sidebar,
header/breadcrumbs, account menu, service connections, mobile navigation and footer.
Page implementations, global palette, typography tokens and brand assets are unchanged.
This builds on existing authentication/permissions and the read-only service endpoint;
there is no processing/retrieval dependency or new application feature/API.

## Direction and structure

Preserve the forest/sage identity and Manrope. Navigation is the primary orientation;
breadcrumbs support location; account/service controls are secondary. Group related
links tightly and separate Workspace from Management. Keep the 252px desktop sidebar,
1540px content maximum and existing page gutters. Desktop header remains 82px;
mobile uses one 76px row, with expandable service details instead of a wrapped status row.

`AppShell` keeps auth loading/errors, login bypass, route permission guards and the page
slot. `layout/navigation.ts` centralizes route matching and permissions for header/sidebar.
`AppSidebar` has a compact existing brand, active chevron, independently scrolling links
and fixed lower guidance/account controls. The content is retained without the old
boxed guidance card. `AppHeader` adds nested breadcrumbs with descriptive detail labels;
UUIDs never become breadcrumb text. `AccountMenu` uses shared Radix/shadcn primitives.

Service checks retain their existing authenticated GET, timeout and polling behavior.
All four named indicators remain visible on wide headers. Compact headers expose the
same information in an accessible popover, including messages, manual refresh and the
administrator-only System Health link. Model reachability/residency and standby stay
distinct; worker presence never means indexing readiness. No fabricated counts or
unimplemented search controls are introduced.

The mobile drawer retains route dismissal, Escape/focus return and desktop-resize
closure. Links have visible focus on forest, menus portal outside scrolling containers,
and reduced-motion rules suppress transitions. Account actions reuse existing auth;
notifications retain the global top-right Sonner toaster.

## Verification

20 December 2026: `.venv/bin/python scripts/check.py` passed, including **1,152 Python
tests, two skips**, container integration, schema checks, frontend typechecking and
production compilation. Standalone frontend typechecking also passed.

Rendered Chrome checks passed at 1440, 1024, 768, 390 and 320px widths with no root
horizontal overflow. Checked account-menu keyboard opening, Escape/focus return,
mobile drawer dismissal on navigation, operator navigation/route guards and sign-out.
Service fixtures verified ready (green), warming (amber) and failure (red), plus the
manual-refresh toast. Screenshots were reviewed for desktop, mobile, menus and drawer.
These browser checks used isolated API/auth fixtures, not real credentials, model
requests or application database writes. Native Safari/Windows rendering is unverified.

Page source, global styles and the Brand component have no changes relative to the
main branch used for this feature. Impeccable's context engine was unavailable earlier
in this session; the documented fallback and local layout/craft references were used.
No skill-engine scan is claimed.
