# UI01 shared layout refinement

Owner: Mohamed Elgheith. Mode: **Operate**. Scope is the shared shell only: sidebar,
header/breadcrumbs, account menu, service connections, mobile navigation and footer.
Page implementations, global palette, typography tokens and brand assets are unchanged.
This builds on existing authentication/permissions and the read-only service endpoint;
there is no processing/retrieval dependency or new application feature/API.

A later change in the same shell adds a collapsible desktop icon rail and an explicit
confirmation before interactive sign-out.

## Direction and structure

Preserve the forest/sage identity and Manrope. Navigation is the primary orientation;
breadcrumbs support location; account/service controls are secondary. Group related
links tightly and separate Workspace from Management. Keep the 252px expanded desktop
sidebar, 1540px content maximum and existing page gutters. At 1024px and above, a header
toggle collapses the sidebar to a 76px icon-only rail and persists the choice in
`localStorage`; expanded remains the default. The rail keeps every permitted link,
active-route highlight, account-settings link and sign-out action with accessible
names/titles, while the content margin follows the sidebar width. Reduced-motion rules
suppress the width transition. Desktop header remains 82px; mobile uses one 76px row,
with expandable service details instead of a wrapped status row.

`AppShell` keeps auth loading/errors, login bypass, route permission guards and the page
slot, and owns the sidebar collapse and sign-out confirmation state. `layout/navigation.ts`
centralizes route matching and permissions for header/sidebar. `AppSidebar` has a compact
existing brand, active chevron, independently scrolling links and fixed lower
guidance/account controls. In the rail, wordmark, labels and guidance are hidden visually
while remaining accessible via landmarks, `aria-label` and titles. The content is retained
without the old boxed guidance card. `AppHeader` adds nested breadcrumbs with descriptive
detail labels and the desktop collapse toggle; UUIDs never become breadcrumb text.
`AccountMenu` uses shared Radix/shadcn primitives. Both it and the sidebar footer request
sign-out through `SignOutDialog`, an `AlertDialog` that requires confirmation (or Cancel /
Escape) before `AuthProvider.signOut()` clears the session and returns to `/login`.
Password-change sign-out and the auth-error “Return to sign in” recovery stay direct
because they are not an interactive sign-out of a healthy session.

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

20 December 2026 (collapsible rail and sign-out confirmation): `.venv/bin/python
scripts/check.py` passed, including **1,209 Python tests passed, three skipped**, the
37-contract schema bundle, container integration/storage round trip, offline worker CV
runtime, migrations and schema drift, frontend typechecking and production compilation.
Standalone `npm run typecheck` also passed.

Headless Chrome 159 fixture checks at 1440, 1024, 768, 390 and 320px covered the
desktop expanded/collapsed widths (252px/76px), content margin, persisted preference
across reload, keyboard Space toggle, icon-only accessible names/titles and active-route
highlight. Both sidebar and account-menu sign-out opened the confirmation dialog with
focus on Cancel; Escape and Cancel left the session intact, while Confirm cleared the
session, routed to `/login` and showed the sign-out toast. The mobile drawer stayed
full-width and opened the same confirmation. No root horizontal overflow occurred and
screenshots were reviewed for expanded, collapsed, dialog, mobile and 1024px layouts.
Impeccable's detect scan on the six changed UI files reported no findings.

Earlier shared-shell verification (20 December 2026): full local gate passed then
(1,152 tests, two skips), and fixture browser checks at 320–1440px covered account-menu
keyboard opening, Escape/focus return, drawer dismissal, service states, role guards and
sign-out. Browser checks above used isolated API/auth fixtures and a synthetic session
token, not real credentials, model requests or application database writes. Native
Safari/Windows rendering is unverified. Global styles and palette are unchanged; `Brand`
adds an `iconOnly` option for the rail without changing its asset or expanded rendering.
