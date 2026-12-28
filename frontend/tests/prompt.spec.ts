import { test, expect } from "@playwright/test";

test.beforeEach(async ({ page }) => {
  await page.route("**/health", (r) => r.fulfill({ json: { status: "ok" } }));
  await page.goto("/");
});

test("la limite compte les caractères Unicode sans tronquer le prompt", async ({
  page,
}) => {
  const textbox = page.getByRole("textbox");
  const launch = page.getByRole("button", { name: "Lancer la simulation" });
  await textbox.fill("   ");
  await expect(launch).toBeDisabled();
  const text = "a".repeat(11999) + "🚀";
  await textbox.fill(text + "x");
  await expect(launch).toBeDisabled();
  await expect(page.getByRole("alert")).toContainText("12 000");
  await expect(textbox).toHaveValue(text + "x");
  await textbox.fill(text);
  await expect(launch).toBeEnabled();
  await expect(page.getByRole("alert")).toHaveCount(0);
});

test("les PDF invalides sont refusés localement sans perdre le prompt", async ({
  page,
}) => {
  const input = page.locator('input[type="file"]');
  const textbox = page.getByRole("textbox");
  await textbox.fill("Mon projet");
  let calls = 0;
  await page.route("**/uploads", (route) => {
    calls++;
    return route.abort();
  });
  for (const [name, mimeType, contents, message] of [
    ["autre.txt", "text/plain", "test", "Sélectionnez"],
    ["vide.pdf", "application/pdf", "", "vide"],
    ["faux.pdf", "application/pdf", "invalid", "en-tête"],
    ["image.pdf", "image/png", "image", "Sélectionnez"],
  ]) {
    await input.setInputFiles({
      name,
      mimeType,
      buffer: Buffer.from(contents),
    });
    await expect(page.getByRole("alert")).toContainText(message);
  }
  await input.evaluate((element) => {
    const transfer = new DataTransfer();
    transfer.items.add(
      new File([new Uint8Array(10485761)], "grand.pdf", {
        type: "application/pdf",
      }),
    );
    (element as HTMLInputElement).files = transfer.files;
    element.dispatchEvent(new Event("change", { bubbles: true }));
  });
  await expect(page.getByRole("alert")).toContainText("dépasse");
  await expect(textbox).toHaveValue("Mon projet");
  expect(calls).toBe(0);
});

test("le même PDF peut être réessayé et son reçu survit au rechargement", async ({
  page,
}) => {
  const id = "32100000-0000-4444-8888-012345678912";
  const file = {
    name: "exemple.PDF",
    mimeType: "application/pdf",
    buffer: Buffer.from("%PDF-1.7\n"),
  };
  const input = page.locator("input[type=file]");
  let calls = 0;
  await page.route("**/uploads", (route) =>
    ++calls === 1
      ? route.fulfill({ status: 503, json: { detail: "Storage unavailable." } })
      : route.fulfill({
          status: 201,
          json: { upload_id: id, original_name: file.name, size_bytes: 9 },
        }),
  );
  await input.setInputFiles(file);
  await expect(page.getByRole("alert")).toContainText("HTTP 503");
  await input.setInputFiles(file);
  await expect(page.getByRole("status")).toContainText(id);
  await page.reload();
  await expect(page.getByRole("status")).toContainText(id);
  await expect(page.getByText("Lancer la simulation")).toBeDisabled();
  expect(calls).toBe(2);
});
