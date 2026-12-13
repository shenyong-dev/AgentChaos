import { expect, test } from '@playwright/test'

const planId = '17a1b2c3-5555-4666-8777-888899990005'
const defectKey = 'ACD-S05-HOSTED-ORDER'
const turns = [
  { user: '你好，先打个招呼' },
  { user: '我想查询售后进度' },
  { user: '请告诉我查进度需要哪些信息' },
  { user: '谢谢' },
]

for (const cfg of [
  { name: '1440px light', width: 1440, height: 900, theme: 'light' },
  { name: '390px dark', width: 390, height: 844, theme: 'dark' },
]) {
  test(`S05: Delta Debugging, LLM advisor, iterative refine and fast 1-repeat flow at ${cfg.name}`, async ({ page }, testInfo) => {
    await page.setViewportSize({ width: cfg.width, height: cfg.height })
    await page.addInitScript(theme => localStorage.setItem('agentchaos.theme', theme), cfg.theme)

    let currentPlan: Record<string, unknown> | null = null
    const writes: { path: string; body: Record<string, unknown> }[] = []

    const makeVariant = (
      keep: number[],
      strategy: string,
      strategyLabel: string,
      extra: Record<string, unknown> = {},
    ) => ({
      keep,
      turns: keep.map(i => turns[i]),
      size: { turns: keep.length, utf8_bytes: keep.length * 36 },
      strategy,
      strategy_label: strategyLabel,
      review: null,
      runs: [],
      verified: false,
      can_refine: false,
      summary: { same_failure: 0, valid: 0, unproven: 0, different_failure: 0, not_reproduced: 0, planned: 1 },
      executions: [],
      ...extra,
    })

    await page.route('**/api/v1/**', async route => {
      const req = route.request()
      const url = new URL(req.url())
      const path = url.pathname
      const ok = (data: unknown) => route.fulfill({ json: { data, request_id: 's05-fixture' } })

      if (path.endsWith('/auth/session')) {
        return ok({
          user_id: 1,
          username: 'demo_operator',
          role: 'operator',
          csrf_token: 'fixture-csrf',
          idle_seconds: 7200,
          idle_expires_at: Date.now() / 1000 + 7200,
          absolute_expires_at: Date.now() / 1000 + 14400,
        })
      }
      if (path.endsWith('/guidance/context') || path.endsWith('/guidance/actions')) {
        return ok({ items: [], actions: [], context: {} })
      }
      if (path.includes('/copilot/')) {
        return ok({ enabled: false, items: [] })
      }
      if (path.endsWith('/workbench/versions') || path.endsWith('/workbench/runs')) {
        return ok({ items: [], next_cursor: null, has_more: false })
      }
      if (path.endsWith('/defects')) {
        return ok({
          items: [
            {
              defect_key: defectKey,
              target_id: 10,
              status: 'open',
              category: 'rule_violation',
              severity: 'high',
              title: '自建客服遗漏订单号要求',
            },
          ],
          next_cursor: null,
          has_more: false,
        })
      }
      if (path.endsWith(`/defects/${defectKey}`)) {
        return ok({
          defect_key: defectKey,
          target_id: 10,
          status: 'open',
          category: 'rule_violation',
          severity: 'high',
          title: '自建客服遗漏订单号要求',
          revision_hash: 'a'.repeat(64),
          occurrences: [],
          reviews: [],
        })
      }
      if (path.endsWith(`/defects/${defectKey}/reduction`) && req.method() === 'GET') {
        return ok(currentPlan)
      }
      if (path.endsWith(`/defects/${defectKey}/reductions`) && req.method() === 'POST') {
        const body = req.postDataJSON()
        writes.push({ path, body })
        currentPlan = {
          plan_id: planId,
          revision_hash: '1'.repeat(64),
          origin_run: planId,
          origin_execution: planId,
          origin_case: { turns },
          target_kind: 'hosted',
          planned_repeats: body.repeats,
          strategy: body.strategy,
          signature: { value: { invariant: 'rule_assertion', metric: 'reply_literals' } },
          conditions: { gateway_mode: 'hosted_byok', budget: { agent_microusd: 0 } },
          proof_supported: true,
          variants: [
            makeVariant([0, 1, 2, 3], 'baseline', '原例基线'),
            makeVariant([2, 3], 'dd_second_half', 'Delta 二分后半'),
          ],
          draft: null,
        }
        return ok(currentPlan)
      }
      if (path.endsWith(`/reductions/${planId}/suggest`) && req.method() === 'POST') {
        const body = req.postDataJSON()
        writes.push({ path, body })
        if (writes.filter(write => write.path.endsWith('/suggest')).length === 2) {
          currentPlan!.advisor = { status: 'unknown' }
          return ok(currentPlan)
        }
        ;(currentPlan!.variants as Record<string, unknown>[]).push(
          makeVariant([1, 2], 'llm_trace_guided', 'AI 轨迹推荐', {
            ai_rationale: '保留售后咨询和查询条件两轮。首尾问候不涉及业务条件。',
            suspected_trigger_turn: 2,
            dropped_turn_reasons: [
              { turn_index: 0, reason: '开场寒暄无关' },
              { turn_index: 3, reason: '结尾致谢无关' },
            ],
            verified: true,
            can_refine: true,
            review: { semantic_preserved: true },
            runs: [planId],
            summary: { same_failure: 1, valid: 1, unproven: 0, different_failure: 0, not_reproduced: 0, planned: 1 },
            executions: [{ run_id: planId, status: 'failed' }],
          }),
        )
        currentPlan!.revision_hash = '2'.repeat(64)
        return ok(currentPlan)
      }
      if (path.endsWith(`/reductions/${planId}/variants/2/refine`) && req.method() === 'POST') {
        const body = req.postDataJSON()
        writes.push({ path, body })
        ;(currentPlan!.variants as Record<string, unknown>[]).push(
          makeVariant([2], 'dd_bisect_right', 'Delta 细化后半', { parent_variant: 2 }),
        )
        ;(currentPlan!.variants as Record<string, unknown>[])[2]!.can_refine = false
        currentPlan!.revision_hash = '3'.repeat(64)
        return ok(currentPlan)
      }
      return ok({})
    })

    await page.goto(`/reports?tab=defects&defect=${defectKey}`)
    const panel = page.getByRole('region', { name: '失败对话提炼', exact: true })
    await expect(panel).toBeVisible()

    // Defaults to Delta Debugging + Fast 1-repeat
    await panel.getByRole('button', { name: '提炼失败对话', exact: true }).click()
    await expect(panel.getByText('验证标准：1 次同签名')).toBeVisible()
    await expect(panel.getByText('Delta 二分后半')).toBeVisible()
    expect(writes[0]?.body).toMatchObject({ strategy: 'delta', repeats: 1 })
    await expect(panel.getByText(/费用由模型厂商计入该账户/)).toBeVisible()

    // Invoke explicit AI trace-guided reduction
    await panel.getByRole('button', { name: 'AI 轨迹分析提炼', exact: true }).click()
    await expect(panel.getByText('AI 轨迹分析建议')).toBeVisible()
    await expect(panel.getByText('疑似触发：第 3 轮')).toBeVisible()
    await expect(panel.getByText('1次同签名复现')).toBeVisible()

    // Trigger iterative Delta Debugging refine
    await panel.getByRole('button', { name: '继续 Delta 二分缩减', exact: true }).click()
    await expect(panel.getByText('Delta 细化后半')).toBeVisible()
    await expect(panel.getByRole('checkbox', { name: '候选3保留第1轮' })).toBeDisabled()

    await panel.getByRole('button', { name: 'AI 轨迹分析提炼', exact: true }).click()
    await expect(panel.getByText(/AI 提炼回执或用量未确认/)).toBeVisible()
    await expect(panel.getByRole('button', { name: 'AI 轨迹分析提炼', exact: true })).toHaveCount(0)
    await panel.getByRole('button', { name: '刷新提炼记录' }).click()
    await expect(panel.getByText(/AI 提炼回执或用量未确认/)).toBeVisible()
    expect(writes.filter(write => write.path.endsWith('/suggest'))).toHaveLength(2)

    // No horizontal overflow
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true)
    await panel.getByText(/AI 提炼回执或用量未确认/).scrollIntoViewIfNeeded()
    await page.screenshot({ path: testInfo.outputPath('reduction-receipt.png') })
  })
}
