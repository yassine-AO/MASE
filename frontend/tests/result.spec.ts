import { test, expect } from "@playwright/test";

const id = "32100000-0000-4444-8888-012345678912";
const base = {
  description: "Organiser une expérimentation.",
  key_risks: [],
  feasibility_notes: [],
  action_plan: [],
};
const run = {
  run_id: id,
  status: "completed",
  created_at: "2026-12-23T12:00:00Z",
  plan_id: "brainstorm.standard.v1",
  user_input: "Réduire le gaspillage sur le campus",
  final_result: {
    summary: "Un pilote sur le campus permettra de mesurer la demande.",
    recommended_ideas: [
      {
        ...base,
        idea_id: "b",
        title: "Créer une application",
        priority_rank: 2,
      },
      {
        ...base,
        idea_id: "a",
        title: "Distribuer les invendus",
        priority_rank: 1,
        key_risks: ["Mobilisation insuffisante"],
        feasibility_notes: ["Partenariat existant"],
        action_plan: ["Fixer un créneau", "Recruter des bénévoles"],
      },
    ],
    next_steps: ["Mesurer le volume redistribué"],
    confidence_notes: "Le volume disponible reste à confirmer.",
  },
};
const events = [
  {
    agent_id: "brainstorm.generator",
    output: { ideas: [{ id: "a", target_users: ["Étudiants"] }] },
  },
  {
    agent_id: "brainstorm.critic",
    output: {
      critiques: [
        { idea_id: "b", weaknesses: ["Coûts de maintenance"] },
        { idea_id: "a", strengths: ["Faible coût"] },
      ],
    },
  },
  {
    agent_id: "brainstorm.feasibility",
    output: {
      assessments: [
        { idea_id: "a", constraints: ["Respect de la chaîne du froid"] },
      ],
    },
  },
].map((payload, i) => ({
  event_type: "agent.completed",
  run_id: id,
  timestamp: run.created_at,
  sequence_number: i + 1,
  payload: { ...payload, step_id: "step" + i },
}));

test.beforeEach(async ({ page }) => {
  await page.route("**/health", (r) => r.fulfill({ json: { status: "ok" } }));
});
test("classement, actions et références propres à chaque idée", async ({
  page,
}) => {
  await page.route("**/trace", (r) => r.fulfill({ json: { run, events } }));
  await page.goto("/#/run/" + id);
  const result = page.getByRole("region", { name: "Synthèse" });
  const ideas = result.locator(".idea");
  await expect(ideas.first().locator("summary").first()).toContainText(
    "Distribuer les invendus",
  );
  await expect(ideas.first().locator("ol li")).toHaveText([
    "Fixer un créneau",
    "Recruter des bénévoles",
  ]);
  await expect(
    result.getByText("Le volume disponible reste à confirmer."),
  ).toBeVisible();
  await expect(result.getByText("Mesurer le volume redistribué")).toBeVisible();
  await ideas
    .first()
    .getByText(/Analyse critique · événement/)
    .click();
  await expect(ideas.first().getByText("Faible coût")).toBeVisible();
  await expect(ideas.first()).not.toContainText("Coûts de maintenance");
  await ideas.last().getByText("Créer une application").click();
  await ideas
    .last()
    .getByText(/Analyse critique · événement/)
    .click();
  await expect(ideas.last().getByText("Coûts de maintenance")).toBeVisible();
  await expect(ideas.last().getByText("Risques")).toHaveCount(0);
  await expect(ideas.last().locator(".references summary")).toHaveCount(1);
  await expect(ideas.first().locator(".references summary")).toHaveCount(3);
  await page.evaluate(() => document.fonts.ready);
  await page.screenshot({ path: "test-results/results.png", fullPage: true });
  await page.setViewportSize({ width: 375, height: 812 });
  expect(
    await page.evaluate(() => document.body.scrollWidth),
  ).toBeLessThanOrEqual(375);
  await page.screenshot({
    path: "test-results/results-mobile.png",
    fullPage: true,
  });
});

test("sans notes ni références, seules les informations disponibles apparaissent", async ({
  page,
}) => {
  const final_result = {
    ...run.final_result,
    next_steps: [],
    confidence_notes: null,
  };
  await page.route("**/trace", (r) =>
    r.fulfill({ json: { run: { ...run, final_result }, events: [] } }),
  );
  await page.goto("/#/run/" + id);
  const result = page.getByRole("region", { name: "Synthèse" });
  await expect(result.getByText(/Aucune contribution/).first()).toBeVisible();
  await expect(result.getByText("Note de confiance")).toHaveCount(0);
  await expect(result.getByText("Prochaines étapes")).toHaveCount(0);
});
