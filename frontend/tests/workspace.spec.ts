import { test, expect } from "@playwright/test";
const id = "32100000-0000-4444-8888-012345678912";
const path = "/api/v1/runs/" + id;
const event = (sequence_number: number, event_type: string) => ({
  run_id: id,
  sequence_number,
  event_type,
  timestamp: new Date().toISOString(),
  payload: { agent_id: "brainstorm.generator", step_id: "generate" },
});
test.beforeEach(async ({ page }) => {
  await page.route("**/health", (r) => r.fulfill({ json: { status: "ok" } }));
});
test("validation, PDF séparé et erreur API sur mobile", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 812 });
  await page.route("**/uploads", (r) =>
    r.fulfill({
      json: { upload_id: id, original_name: "test.pdf", size_bytes: 100 },
    }),
  );
  await page.route("**/runs", (r) => {
    expect(r.request().postDataJSON()).toEqual({
      prompt: "Test",
      service: "brainstorm",
    });
    return r.fulfill({ status: 503, json: { detail: "Service unavailable." } });
  });
  await page.goto("/");
  const submit = page.getByText("Lancer la simulation");
  await expect(submit).toBeDisabled();
  await page.locator("input").setInputFiles({
    name: "test.pdf",
    mimeType: "application/pdf",
    buffer: Buffer.from("%PDF-1.7\n"),
  });
  await expect(page.getByText(id)).toBeVisible();
  await page.getByRole("textbox").fill(" Test ");
  await submit.click();
  await expect(page.getByRole("alert")).toContainText("HTTP 503");
  expect(
    await page.evaluate(() => document.body.scrollWidth),
  ).toBeLessThanOrEqual(375);
});
test("suivi, reconnexion, dédoublonnage et échec terminal", async ({
  page,
}) => {
  await page.route("**/runs", (r) =>
    r.fulfill({
      json: {
        run_id: id,
        status: "pending",
        run_url: path,
        events_url: path + "/events",
        trace_url: path + "/trace",
      },
    }),
  );
  await page.route("**/" + id, (r) =>
    r.fulfill({
      json: {
        run_id: id,
        created_at: new Date().toISOString(),
        plan_id: null,
        status: "failed",
        user_input: "Défi",
        error: { error_code: "TIMEOUT_ERROR", message: "Délai dépassé" },
      },
    }),
  );
  const cursors: string[] = [];
  let disconnect: () => void;
  await page.routeWebSocket(/events/, (ws) => {
    cursors.push(new URL(ws.url()).searchParams.get("after")!);
    ws.send(JSON.stringify(event(1, "agent.started")));
    if (cursors.length === 1) disconnect = () => void ws.close();
    else {
      ws.send(JSON.stringify(event(2, "agent.failed")));
      ws.send(JSON.stringify(event(3, "run.failed")));
    }
  });
  await page.goto("/");
  await page.getByRole("textbox").fill("Défi");
  await page.getByText("Lancer la simulation").click();
  await expect(page.getByText("En cours", { exact: true })).toBeVisible();
  disconnect!();
  await expect(page.getByRole("alert")).toContainText("Délai dépassé");
  expect(cursors).toEqual(["0", "1"]);
  await expect(page.locator("summary")).toHaveCount(3);
});
test("simulation réelle, historique et rejeu", async ({ page }) => {
  test.skip(process.env.MASE_E2E !== "1", "Nécessite FastAPI et PostgreSQL");
  await page.unroute("**/health");
  await page.goto("/");
  await expect(page.getByText("API connectée")).toBeVisible();
  await page.screenshot({ path: "test-results/workspace.png", fullPage: true });
  const pdf = await page.pdf();
  await page.locator("input").setInputFiles({
    name: "atelier.pdf",
    mimeType: "application/pdf",
    buffer: pdf,
  });
  await expect(page.getByRole("status")).toContainText("atelier.pdf");
  await page.getByText("Évaluer un projet").click();
  const streamed: { event_id: string; sequence_number: number }[] = [];
  const stream = page.waitForEvent("websocket", (socket) =>
    new URL(socket.url()).pathname.endsWith("/events"),
  );
  page.on("websocket", (socket) => {
    if (!new URL(socket.url()).pathname.endsWith("/events")) return;
    socket.on("framereceived", (frame) => {
      const { event_id, sequence_number } = JSON.parse(
        frame.payload.toString(),
      );
      streamed.push({ event_id, sequence_number });
    });
  });
  const accepted = page.waitForResponse(
    (r) => r.url().endsWith("/api/v1/runs") && r.request().method() === "POST",
  );

  await page.getByText("Lancer la simulation").click();
  const response = await accepted;
  expect(response.status()).toBe(202);
  const { run_id, events_url, trace_url } = await response.json();
  expect(new URL((await stream).url()).pathname).toBe(events_url);
  const heading = page.getByRole("heading", { name: "Synthèse", exact: true });
  await expect(heading).toBeVisible({ timeout: 15000 });
  const run = page.url().split("/").pop()!;
  expect(run).toBe(run_id);
  const summary = await page.locator(".overview").innerText();
  expect(summary.length).toBeGreaterThan(0);
  const traceResponse = page.waitForResponse((r) =>
    r.url().endsWith(trace_url),
  );

  await page.getByText("Historique").click();
  await page.locator('a[href="#/run/' + run + '"]').click();
  await expect(heading).toBeVisible();
  const trace = await (await traceResponse).json();
  expect(trace.run.run_id).toBe(run);
  expect(trace.run.status).toBe("completed");
  const recorded = trace.events.map(
    (event: { event_id: string; sequence_number: number }, i: number) => {
      expect(event.sequence_number).toBe(i + 1);
      expect(event.event_id).toBeTruthy();
      return {
        event_id: event.event_id,
        sequence_number: event.sequence_number,
      };
    },
  );
  expect(streamed).toEqual(recorded);
  expect(trace.messages.length).toBeGreaterThan(0);
  await expect(page.getByRole("region", { name: "Décision de routage" })).toContainText("4 agents");
  await expect(page.locator(".overview")).toHaveText(summary);
  await expect(page.locator(".references summary").first()).toBeVisible();
  await page.reload();
  await expect(page.locator(".overview")).toHaveText(summary);
  await page.screenshot({ path: "test-results/run.png", fullPage: true });
  expect(streamed).toEqual(recorded);
  console.log(
    "Run",
    run,
    "·",
    streamed.length,
    "événements WebSocket identiques à la trace ·",
    trace.messages.length,
    "messages",
  );

  const events = await page.locator(".card").last().locator("summary").count();
  expect(events).toBeGreaterThan(3);
  await page.getByText("Rejouer", { exact: true }).click();
  await page.getByRole("button", { name: "Pause" }).click();
  await page.getByRole("slider").press("End");
  await expect(page.getByRole("slider")).toHaveValue(
    String(trace.events.length),
  );
  await expect(page.locator(".card").last().locator("summary")).toHaveCount(
    events,
  );
});

test("navigation entre atelier, historique et simulation sur mobile et ordinateur", async ({
  page,
}) => {
  const run = {
    run_id: id,
    plan_id: "brainstorm.standard.v1",
    status: "completed",
    final_result: {
      summary: "Synthèse du test",
      recommended_ideas: [
        {
          idea_id: "a",
          title: "Idée",
          description: "Test",
          priority_rank: 1,
          key_risks: [],
          feasibility_notes: [],
          action_plan: [],
        },
      ],
      next_steps: [],
      confidence_notes: null,
    },
    created_at: "2026-12-23T12:00:00Z",
    duration_ms: 120,
    user_input: "Tester la navigation",
  };
  await page.route("**/runs?*", (r) =>
    r.fulfill({ json: { items: [run], next_offset: null } }),
  );
  await page.route("**/trace", (r) => r.fulfill({ json: { run, events: [] } }));
  await page.goto("/");
  for (const width of [1440, 375]) {
    await page.setViewportSize({ width, height: 900 });
    await expect(page.getByRole("textbox")).toBeVisible();
    await page.evaluate(() => document.fonts.ready);
    await page.screenshot({
      path: "test-results/atelier-" + width + ".png",
      fullPage: true,
    });
    await page.getByRole("link", { name: "Historique" }).click();
    await page.getByRole("link", { name: /Brainstorm · Standard/ }).click();
    await expect(page.getByText(run.user_input)).toBeVisible();
    expect(
      await page.evaluate(() => document.body.scrollWidth),
    ).toBeLessThanOrEqual(width);
    await page.goBack();
    await expect(
      page.getByRole("heading", { name: "Historique" }),
    ).toBeVisible();
    await page.getByRole("link", { name: "Atelier" }).click();
  }
});
