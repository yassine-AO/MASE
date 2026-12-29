import { expect, test } from "@playwright/test";

test("Research · rapport, extrait et relecture", async ({ page }) => {
  test.skip(process.env.MASE_E2E !== "1", "Nécessite FastAPI en mode recherche mock et PostgreSQL");
  await page.goto("/");
  await page.getByLabel("Service").selectOption("research");
  await page.getByRole("textbox").fill("Quelles différences entre Kafka et RabbitMQ pour la conservation et la relecture ?");
  await page.getByRole("button", { name: "Lancer la recherche" }).click();
  const report = page.getByRole("article", { name: "Rapport de recherche" });
  await expect(report).toContainText("Fixtures synthétiques", { timeout: 20000 });
  await expect(report).toContainText("RabbitMQ Streams");
  await report.locator("summary").first().click();
  await expect(report.locator("blockquote").first()).toBeVisible();
  await expect(report.locator("blockquote").first()).toContainText("Kafka retains records");
  await expect(page.getByText("Vérification des preuves").first()).toBeVisible();
  await page.reload();
  await expect(report).toContainText("RabbitMQ Streams");
  await page.getByRole("link", { name: "Historique" }).click();
  await expect(page.getByText("research.standard.v1").first()).toBeVisible();
});
