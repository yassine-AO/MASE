import { test, expect } from "@playwright/test";

test("Brainstorm · décision en direct et après relecture", async ({ page }) => {
  test.skip(process.env.MASE_E2E !== "1", "Nécessite FastAPI et PostgreSQL");
  await page.setViewportSize({ width: 375, height: 812 });
  await page.goto("/");
  await page.getByRole("textbox").fill("Donne deux noms sans étude de faisabilité.");
  await page.getByText("Lancer la simulation").click();
  const card = page.getByRole("region", { name: "Décision de routage" });
  await expect(card).toContainText("Réponse directe · 1 agent");
  await expect(card).toContainText("négation");
  await expect(page.getByRole("heading", { name: "Réponse", exact: true })).toBeVisible();
  await expect(page.locator(".ref-empty")).toHaveCount(0);
  await page.reload();
  await expect(card).toContainText("Classement par IA");
  await expect(card).toContainText("négation");
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(375);
});
