import { test, expect } from "@playwright/test";

test.beforeEach(async ({ page }) => {
  await page.route("**/health", (route) =>
    route.fulfill({ json: { status: "ok" } }),
  );
});

test("un historique invalide reste récupérable après actualisation", async ({
  page,
}) => {
  let valid = false;
  await page.route("**/api/v1/runs?*", (route) => {
    const url = new URL(route.request().url());
    expect(url.searchParams.get("limit")).toBe("10");
    expect(url.searchParams.get("offset")).toBe("0");
    return route.fulfill({
      json: valid ? { items: [], next_offset: null } : { items: [{}] },
    });
  });
  await page.goto("/#/history");
  await expect(page.getByRole("alert")).toContainText("Réponse API invalide");
  valid = true;
  await page.getByRole("button", { name: "Actualiser" }).click();
  await expect(page.getByText("Aucune simulation à afficher.")).toBeVisible();
});

test("un envoi interrompu conserve le texte sans renvoyer le POST", async ({
  page,
}) => {
  let calls = 0;
  await page.route("**/api/v1/runs", (route) => {
    calls++;
    return route.abort();
  });
  await page.goto("/");
  await page.getByRole("textbox").fill("Une idée");
  await page.getByText("Lancer la simulation").click();
  await expect(page.getByRole("alert")).toContainText("API inaccessible");
  await expect(page.getByRole("textbox")).toHaveValue("Une idée");
  expect(calls).toBe(1);
});

test("les erreurs de validation PDF sont traduites", async ({ page }) => {
  await page.route("**/api/v1/uploads", (route) => {
    const request = route.request();
    expect(request.headers()["content-type"]).toContain(
      "multipart/form-data; boundary=",
    );
    expect(request.postDataBuffer()?.toString()).toContain('name="file"');
    return route.fulfill({
      status: 422,
      json: { detail: "Encrypted PDFs are not supported." },
    });
  });
  await page.goto("/");
  await page
    .locator("input[type=file]")
    .setInputFiles({
      name: "test.pdf",
      mimeType: "application/pdf",
      buffer: Buffer.from("%PDF-1.7\n"),
    });
  await expect(page.getByRole("alert")).toContainText("PDF chiffrés");
});

test("une trace absente affiche le statut même sans JSON", async ({ page }) => {
  await page.route("**/trace", (route) =>
    route.fulfill({ status: 404, body: "Not found" }),
  );
  await page.goto("/#/run/32100000-0000-4444-8888-012345678912");
  await expect(page.getByRole("alert")).toContainText(
    "Simulation introuvable. (HTTP 404)",
  );
});
