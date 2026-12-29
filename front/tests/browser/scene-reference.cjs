// Optional local browser regression. See docs/Camera_Lines_and_Zones.md.
// Intercept every application API call before opening the disposable editor.
const { chromium } = require("playwright-core");
const assert = require("node:assert/strict");
const test = require("node:test");

test("scene drafts share the geometry recording and require confirmation", async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROME_PATH });
  try {
    const p = await browser.newPage({ viewport: { width: 1440, height: 940 } });
    p.setDefaultTimeout(12000);
    await p.addInitScript(() =>
      sessionStorage.setItem(
        "recallcam.access",
        JSON.stringify({ token: "synthetic", expiresAt: Date.now() + 600000 }),
      ),
    );
    let ready = false,
      count = 0,
      saved = { camera_id: "c1", version: 0, description: null };
    await p.route("**/api/**", async (r) => {
      const req = r.request(),
        path = new URL(req.url()).pathname;
      let json = { items: [], total: 0, page: 1, page_size: 50 },
        status = 200;
      if (path.endsWith("/auth/me"))
        json = {
          user_id: "u1",
          role: "administrator",
          display_name: "Test Admin",
          email: "test@example.test",
          permissions: ["cameras:manage", "footage:read", "videos:manage", "cameras:read"],
        };
      if (path.endsWith("/cameras/c1"))
        json = { camera_id: "c1", name: "Fixture", timezone: "UTC", is_active: true };
      if (path.endsWith("/configuration")) json = { current: null };
      if (path.endsWith("/videos") && ready)
        json = {
          ...json,
          items: [
            {
              video_id: "v1",
              camera_id: "c1",
              recording_start: "2026-01-02T10:30:00Z",
              recording_timezone: "UTC",
              width: 640,
              height: 480,
              thumbnail_url:
                "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///ywAAAAAAQABAAACAUwAOw==",
            },
          ],
          total: 1,
        };
      if (path.endsWith("/generate")) {
        count++;
        await new Promise((resolve) => setTimeout(resolve, 600));
        status = count === 1 ? 504 : 200;
        json =
          count === 1
            ? { detail: "Timeout" }
            : {
                description: "A doorway " + count,
                proof: "f".repeat(64),
                model_id: "test",
                model_version: "1",
              };
      }
      if (path.endsWith("/scene-reference")) {
        if (req.method() === "PUT") {
          const body = req.postDataJSON();
          assert.equal(body.reference_video_id, "v1");
          assert.equal(body.base_version, saved.version);
          saved = { ...saved, description: body.description, version: saved.version + 1 };
        }
        if (req.method() === "DELETE")
          saved = { ...saved, description: null, version: saved.version + 1 };
        json = saved;
      }
      return r.fulfill({
        status,
        json,
        headers: {
          "access-control-allow-origin": "*",
          "access-control-allow-headers": "*",
          "access-control-allow-methods": "GET,POST,PUT,DELETE,OPTIONS",
        },
      });
    });
    await p.goto("http://127.0.0.1:3447/cameras/c1/geometry");
    const panel = p.locator('[aria-labelledby="scene-title"]'),
      field = panel.locator("textarea"),
      btn = (name) => panel.getByRole("button", { name, exact: true });
    await field.waitFor();
    assert.ok((await field.isDisabled()) && (await btn("Generate with AI").isDisabled()));
    ready = true;
    await p.reload();
    await field.fill("Manual draft");
    await btn("Regenerate with AI").click();
    await btn("Generating\u2026").waitFor();
    assert.ok(await field.isDisabled());
    await panel.getByRole("alert").waitFor();
    assert.equal(await field.inputValue(), "Manual draft");
    for (let i of [2, 3]) {
      await btn("Regenerate with AI").click();
      await p.waitForFunction(
        (i) => document.querySelector("#scene-description")?.value.endsWith(String(i)),
        i,
      );
      assert.equal(saved.version, 0);
    }
    await field.fill("Reviewed door");
    await field.press("Tab");
    assert.ok(await panel.evaluate((e) => e.contains(document.activeElement)));
    await btn("Save reference").click();
    await panel.getByText(/Configured/).waitFor();
    assert.equal(saved.description, "Reviewed door");
    for (const width of [1440, 390]) {
      await p.setViewportSize({ width, height: 900 });
      await panel.scrollIntoViewIfNeeded();
      assert.ok(
        await panel.evaluate(
          (e) => e.scrollWidth <= e.clientWidth && e.getBoundingClientRect().right <= innerWidth,
        ),
      );
    }
    await btn("Clear").click();
    await btn("Confirm clear").click();
    await panel.getByText(/No saved reference/).waitFor();
    assert.equal(saved.description, null);
    await p.setViewportSize({ width: 1440, height: 940 });
    const editor = p.getByRole("application", { name: "Line and zone editor" });
    await editor.waitFor();
    await p.getByRole("button", { name: "Add line" }).click();
    await editor.click({ position: { x: 45, y: 55 } });
    await editor.click({ position: { x: 140, y: 55 } });
    await p.getByTitle("Delete line").waitFor();
    await p.getByRole("button", { name: "Add zone" }).click();
    for (const [x, y] of [
      [45, 100],
      [165, 100],
      [165, 210],
    ]) {
      await editor.click({ position: { x, y } });
    }
    await p.getByRole("button", { name: "Finish zone" }).click();
    await p.getByTitle("Delete zone").waitFor();
    assert.equal(saved.description, null);
  } finally {
    await browser.close();
  }
});
