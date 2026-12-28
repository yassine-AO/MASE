import { expect, test } from "@playwright/test";

const makeRun = (i: number, status: string) => ({
  run_id: (10000000 + i).toString() + "-0000-4444-8888-012345678912",
  status,
  created_at: new Date(Date.UTC(2026, 11, 23, 12 - i, 35)).toISOString(),
  plan_id:
    status === "pending"
      ? null
      : [
          "brainstorm.standard.v1",
          "brainstorm.simple.v1",
          "brainstorm.advanced.v1",
        ][i % 3],
  duration_ms:
    status === "running" || status === "pending" ? null : 45 + i * 532,
  user_input: "Simulation " + i,
});
test.beforeEach(async ({ page }) => {
  await page.route("**/health", (r) => r.fulfill({ json: { status: "ok" } }));
  await page.route("**/runs?*", (r) => {
    const params = new URL(r.request().url()).searchParams;
    const offset = Number(params.get("offset"));
    const status = params.get("status");
    const items =
      status === "failed"
        ? [makeRun(offset, "failed")]
        : status
          ? []
          : ["completed", "running", "failed", "pending", "cancelled"].map(
              (s, i) => makeRun(i, s),
            );
    return r.fulfill({
      json: {
        items,
        offset,
        limit: 10,
        next_offset: status === "failed" && !offset ? 10 : null,
      },
    });
  });
  await page.goto("/#/history");
});
test("retour à la page filtrée après consultation et rechargement", async ({
  page,
}) => {
  await page.route("**/trace", (r) =>
    r.fulfill({ json: { run: makeRun(10, "failed"), events: [] } }),
  );
  const filter = page.getByRole("combobox");
  await filter.selectOption("failed");
  await page.getByRole("button", { name: "Suivant" }).click();
  await page.getByRole("link", { name: /10000010/ }).click();
  await expect(page.getByText("Simulation 10")).toBeVisible();
  await page.getByRole("link", { name: "Historique" }).click();
  await page.reload();
  await expect(filter).toHaveValue("failed");
  await expect(page.getByRole("link", { name: /10000010/ })).toBeVisible();
  await expect(page.getByText("Page 2")).toBeVisible();
  await expect(page.getByRole("button", { name: "Suivant" })).toBeDisabled();
  await page.getByRole("button", { name: "Précédent" }).click();
  await expect(page.getByRole("link", { name: /10000000/ })).toBeVisible();
  await page.getByRole("button", { name: "Suivant" }).click();
  await filter.selectOption("cancelled");
  await expect(page.getByText("Page 1")).toBeVisible();
  await expect(
    page.getByText("Aucune simulation pour ce statut."),
  ).toBeVisible();
  await page.getByText("Voir tout l’historique").click();
  await expect(page.locator(".history-list a")).toHaveCount(5);
});
test("les cinq statuts et la durée restent lisibles sur mobile", async ({
  page,
}) => {
  await expect(page.locator(".history-list a")).toHaveCount(5);
  await expect(page.locator(".history-list a").first()).toContainText("45 ms");
  await page.evaluate(() => document.fonts.ready);
  for (const width of [1280, 375]) {
    await page.setViewportSize({ width, height: 860 });
    expect(
      await page.evaluate(() => document.body.scrollWidth),
    ).toBeLessThanOrEqual(width);
    await page.screenshot({
      path: "test-results/history-" + width + ".png",
      fullPage: true,
    });
  }
});
