import { expect, test } from "@playwright/test";

const id = "32100000-0000-4444-8888-012345678912";
const path = "/api/v1/runs/" + id;
const run = {
  run_id: id,
  created_at: new Date().toISOString(),
  plan_id: "brainstorm.standard.v1",
  status: "running",
  user_input: "Explorer la mobilité urbaine",
};
const step = { agent_id: "brainstorm.generator", step_id: "generate" };
function event(sequence_number: number, event_type: string, payload: object) {
  return {
    run_id: id,
    sequence_number,
    event_type,
    payload,
    timestamp: new Date().toISOString(),
  };
}
const initial = [
  event(1, "run.created", { user_input: run.user_input }),
  event(2, "plan.selected", { plan_id: run.plan_id, step_count: 2 }),
  event(3, "agent.started", step),
];

test.beforeEach(async ({ page }) => {
  await page.route("**/health", (r) => r.fulfill({ json: { status: "ok" } }));
  await page.route("**/runs", (r) =>
    r.fulfill({
      status: 202,
      json: {
        run_id: id,
        status: "pending",
        run_url: path,
        trace_url: path + "/trace",
        events_url: path + "/events",
      },
    }),
  );
});

test("une séquence manquante est récupérée et les essais ne doublent pas la progression", async ({
  page,
}) => {
  const cursors: string[] = [];
  let finish: () => void;
  await page.route("**/" + id, (r) =>
    r.fulfill({ json: { ...run, status: "cancelled" } }),
  );
  await page.routeWebSocket(/events/, (ws) => {
    cursors.push(new URL(ws.url()).searchParams.get("after")!);
    const send = (e: object) => ws.send(JSON.stringify(e));
    if (cursors.length === 1) {
      initial.forEach(send);
      send(event(5, "agent.completed", step));
      return;
    }
    send(initial[2]);
    send(event(4, "agent.failed", step));
    send(event(5, "agent.started", step));
    send(
      event(6, "agent.completed", { ...step, metrics: { duration_ms: 24 } }),
    );
    send(event(7, "agent.started", { ...step, step_id: "generate_more" }));
    finish = () => send(event(8, "run.cancelled", { reason: "Arrêt demandé" }));
  });
  await page.goto("/");
  await page.getByRole("textbox").fill(run.user_input);
  await page.getByText("Lancer la simulation").click();
  await expect(page.getByText("Essai 2", { exact: false })).toBeVisible();
  await expect(page.getByText(run.user_input, { exact: true })).toBeVisible();
  await expect(page.getByRole("progressbar")).toHaveAttribute("value", "1");
  await expect(page.getByRole("progressbar")).toHaveAttribute("max", "2");
  await expect(page.getByText("En cours", { exact: true })).toBeVisible();
  expect(cursors).toEqual(["0", "3"]);
  await page.screenshot({ path: "test-results/live.png", fullPage: true });
  finish!();
  await expect(page.getByText("Arrêt demandé", { exact: true })).toBeVisible();
  await expect(page.getByText("Interrompu")).toBeVisible();
  await expect(page.locator("summary")).toHaveCount(8);
});

test("une simulation rouverte reprend au dernier événement puis utilise REST si le curseur est refusé", async ({
  page,
}) => {
  let closed = false;
  let polls = 0;
  await page.route("**/trace", (r) => {
    if (closed) polls++;
    const done = polls >= 2;
    return r.fulfill({
      json: {
        run: done ? { ...run, status: "cancelled" } : run,
        events: done
          ? [...initial, event(4, "run.cancelled", { reason: "Fin du test" })]
          : initial,
      },
    });
  });
  await page.routeWebSocket(/events/, (ws) => {
    expect(new URL(ws.url()).searchParams.get("after")).toBe("3");
    closed = true;
    void ws.close({ code: 4400 });
  });
  await page.goto("/#/run/" + id);
  await expect(page.getByText(/actualisation toutes les/)).toBeVisible();
  await expect(page.getByText("Fin du test", { exact: true })).toBeVisible({
    timeout: 10000,
  });
  expect(polls).toBe(2);
});
