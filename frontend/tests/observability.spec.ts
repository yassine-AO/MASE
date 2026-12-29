import { expect, test } from "@playwright/test";

const runId = "42100000-0000-4444-8888-012345678999";

test.beforeEach(async ({ page }) => {
  await page.route("**/health", (r) => r.fulfill({ json: { status: "ok" } }));
});

test("affiche les métriques, le mode rejeu, la limite atteinte et ne présente jamais un coût inconnu comme gratuit", async ({
  page,
}) => {
  const detail = {
    run_id: runId,
    service: "brainstorm",
    plan_id: "brainstorm.simple.v1",
    status: "failed",
    created_at: "2026-12-29T12:00:00Z",
    updated_at: "2026-12-29T12:00:02Z",
    started_at: "2026-12-29T12:00:00Z",
    completed_at: "2026-12-29T12:00:02Z",
    duration_ms: 2000,
    user_input: "Test budget",
    final_result: null,
    error: {
      error_code: "TOKEN_BUDGET_EXCEEDED",
      message: "Token budget (500) exceeded.",
      run_id: runId,
      step_id: "synthesize",
      agent_id: "brainstorm.synthesizer",
      retryable: false,
      details: { limit: 500, consumed: 520, unit: "tokens" },
    },
    metadata: {},
    execution_summary: {
      run_id: runId,
      service: "brainstorm",
      plan_id: "brainstorm.simple.v1",
      status: "failed",
      error_code: "TOKEN_BUDGET_EXCEEDED",
      termination_reason: "Token budget (500) exceeded.",
      limit_exceeded: "TOKEN_BUDGET_EXCEEDED",
      duration_ms: 2000,
      agent_duration_ms: 1950,
      llm_duration_ms: 1800,
      retry_wait_ms: 0,
      llm_calls: 2,
      llm_calls_completed: 2,
      llm_calls_failed: 0,
      llm_calls_blocked: 1,
      tool_calls: 0,
      tool_calls_completed: 0,
      tool_calls_failed: 0,
      tool_calls_blocked: 0,
      reported_prompt_tokens: 300,
      reported_completion_tokens: 220,
      reported_total_tokens: 520,
      estimated_prompt_tokens: 0,
      estimated_completion_tokens: 0,
      estimated_total_tokens: 0,
      total_tokens: 520,
      unknown_usage_calls: 0,
      usage_reported: true,
      estimated_cost_usd: null,
      known_partial_cost_usd: null,
      cost_known: false,
      cost_status: "unknown",
      is_mock: false,
      budget: {
        max_llm_calls: 10,
        remaining_llm_calls: 8,
        max_tokens: 500,
        remaining_tokens: 0,
        max_cost_usd: null,
        remaining_cost_usd: null,
        max_tool_calls: 10,
        remaining_tool_calls: 10,
        run_timeout_seconds: 60,
        remaining_run_seconds: 58,
        in_flight_llm_calls: 0,
        reserved_tokens: 0,
        reserved_cost_usd: 0,
        llm_calls_blocked: 1,
        tool_calls_blocked: 0,
      },
    },
  };

  const events = [
    {
      event_id: "11111111-1111-4111-8111-111111111111",
      run_id: runId,
      sequence_number: 1,
      timestamp: "2026-12-29T12:00:00Z",
      event_type: "run.created",
      payload: { service: "brainstorm", user_input: "Test budget" },
    },
    {
      event_id: "22222222-2222-4222-8222-222222222222",
      run_id: runId,
      sequence_number: 2,
      timestamp: "2026-12-29T12:00:02Z",
      event_type: "run.failed",
      payload: { error: detail.error, metrics: null },
    },
  ];

  await page.route("**/api/v1/runs/" + runId + "/trace", (r) =>
    r.fulfill({ json: { run: detail, messages: [], events, metrics: [] } }),
  );

  await page.goto("/#/run/" + runId);
  const panel = page.getByLabel("Observabilité et limites");
  await expect(panel).toBeVisible();
  await expect(panel).toContainText("Rejeu");
  await expect(panel).toContainText("520");
  await expect(panel).toContainText("2 LLM · 0 outils");
  await expect(panel).toContainText("Coût inconnu");
  await expect(panel).not.toContainText("$0.00");
  await expect(panel).toContainText("budget maximal de tokens dépassé");

  await page.setViewportSize({ width: 375, height: 900 });
  expect(
    await page.evaluate(() => document.body.scrollWidth),
  ).toBeLessThanOrEqual(375);
});
