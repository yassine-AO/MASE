import { test, expect } from "@playwright/test";

test("PDF · extraction, citations, historique et question", async ({ page }) => {
  test.skip(process.env.MASE_E2E !== "1", "Nécessite le modèle local et le serveur mock");
  test.setTimeout(360000);
  await page.setContent(
    '<p style="break-after:page">The station is in Agadir.</p>' +
    '<p>The wind turbine produces 45 kilowatts.</p>',
  );
  const pdf = await page.pdf();
  await page.goto("/");
  await page.locator("input[type=file]").setInputFiles({
    name: "station.pdf", mimeType: "application/pdf", buffer: pdf,
  });
  await page.getByRole("button", { name: "Résumer le PDF" }).click();
  const result = page.locator(".document-result");
  await expect(result).toContainText("Page 2", { timeout: 300000 });
  await expect(result).toContainText("Agadir");
  await page.reload();
  await expect(result).toContainText("45 kilowatts");
  await page.goto("/");
  await page.getByRole("textbox").fill("Quelle est la puissance de la turbine ?");
  await page.getByRole("button", { name: "Interroger le PDF" }).click();
  await expect(result.locator("section").first()).toContainText("Page 2", { timeout: 20000 });
});
