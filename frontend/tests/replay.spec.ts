import { test, expect } from "@playwright/test";

const id = "32100000-0000-4444-8888-012345678912";
const run = {
  run_id: id,
  status: "cancelled",
  plan_id: "brainstorm.standard.v1",
  created_at: "2026-12-23T12:00:00Z",
  user_input: "Imaginer un campus durable",
};
const step = { step_id: "generate", agent_id: "brainstorm.generator" };
const output = {
  ideas: [
    {
      title: "Atelier de réparation",
      description: "Réparer les vélos du campus",
    },
  ],
};
const events = [
  ["run.created", { user_input: run.user_input }],
  ["plan.selected", { plan_id: run.plan_id, step_count: 2 }],
  ["agent.started", step],
  ["agent.completed", { ...step, output, metrics: { duration_ms: 82 } }],
  [
    "message.sent",
    {
      sender: step.agent_id,
      recipient: "brainstorm.critic",
      message_type: "task.result",
      payload: { output },
    },
  ],
  ["agent.started", { step_id: "review", agent_id: "brainstorm.critic" }],
  ["run.cancelled", { reason: "Test interrompu" }],
].map(([event_type, payload], i) => ({
  run_id: id,
  event_type,
  payload,
  sequence_number: i + 1,
  timestamp: new Date(Date.parse(run.created_at) + 1000 * i).toISOString(),
}));

test.beforeEach(async ({ page }) => {
  await page.route("**/health", (r) => r.fulfill({ json: { status: "ok" } }));
});

test("le rejeu local reconstruit les étapes, les messages et les résultats sans relancer la simulation", async ({
  page,
}) => {
  const calls: string[] = [];
  await page.route("**/api/v1/**", (r) => {
    calls.push(
      r.request().method() + " " + new URL(r.request().url()).pathname,
    );
    return r.fulfill({ json: { run, events: [...events].reverse() } });
  });
  let streams = 0;
  await page.routeWebSocket(/events/, () => {
    streams++;
  });
  await page.goto("/#/run/" + id);
  const slider = page.getByRole("slider");
  const button = (name: string) =>
    page.getByRole("button", { name, exact: true });
  await expect(slider).toHaveValue("7");
  await button("Premier événement").click();
  await expect(slider).toHaveValue("1");
  await expect(button("Événement précédent")).toBeDisabled();
  await button("Événement suivant").click();
  await expect(page.getByRole("progressbar")).toHaveAttribute("value", "0");
  await slider.press("ArrowRight");
  await expect(page.getByText("En cours", { exact: true })).toBeVisible();
  await page.locator("#event-4 summary").click();
  await expect(page.getByRole("progressbar")).toHaveAttribute("value", "1");
  await expect(
    page.getByText("Atelier de réparation", { exact: true }),
  ).toBeVisible();
  await page.locator("#event-5 summary").click();
  await expect(slider).toHaveValue("5");
  await expect(page.locator("#event-5")).toContainText(
    "Génération d’idées → Analyse critique",
  );
  await button("Données complètes").click();
  await expect(page.locator("#event-5 pre")).toContainText(
    "Réparer les vélos du campus",
  );
  await button("Masquer les données").click();
  for (const width of [1280, 375]) {
    await page.setViewportSize({ width, height: 900 });
    expect(
      await page.evaluate(() => document.body.scrollWidth),
    ).toBeLessThanOrEqual(width);
    await page.screenshot({
      path: "test-results/replay-" + width + ".png",
      fullPage: true,
    });
  }
  await button("Événement précédent").click();
  await expect(slider).toHaveValue("4");
  await button("Dernier événement").click();
  await expect(page.getByText("Interrompu", { exact: true })).toBeVisible();
  await page.getByLabel("Vitesse du rejeu").selectOption("0.5");
  await button("Rejouer").click();
  await button("Pause").click();
  await expect(slider).toHaveValue("1");
  await page.getByLabel("Vitesse du rejeu").selectOption("4");
  await button("Continuer").click();
  await expect(button("Rejouer")).toBeVisible();
  await expect(slider).toHaveValue("7");
  expect(calls.every((c) => c === "GET /api/v1/runs/" + id + "/trace")).toBe(
    true,
  );
  expect(streams).toBe(0);
});
test("une trace vide ne propose pas de lecture", async ({ page }) => {
  await page.route("**/trace", (r) => r.fulfill({ json: { run, events: [] } }));
  await page.goto("/#/run/" + id);
  await expect(page.getByText("Aucun événement enregistré.")).toBeVisible();
  await expect(page.getByRole("slider")).toHaveCount(0);
});

test("une trace discontinue est signalée avant le rejeu", async ({ page }) => {
  await page.route("**/trace", (r) =>
    r.fulfill({ json: { run, events: [events[0], events[2]] } }),
  );
  await page.goto("/#/run/" + id);
  await expect(page.getByRole("alert")).toContainText("Trace incomplète");
  await expect(page.getByRole("slider")).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Réessayer" })).toBeVisible();
});
