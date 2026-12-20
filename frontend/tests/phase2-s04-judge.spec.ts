import { expect, test } from '@playwright/test'
import { resolve } from 'node:path'

const execId = '9ab284d0-50cf-4f83-9ac0-000000000504'
const hash = 'e'.repeat(64)
const evidence = process.env.AC_E2E_EVIDENCE_DIR
const calibrated = {
  result_hash: 'f'.repeat(64), status: 'passed', source: 'ai_assistance_only',
  mode: 'offline_double', input_hash: hash,
  protocol: { model: 'deepseek-chat', threshold: 0.8, version: 'T17B-v2' },
  assessment: {
    support: { label: 'supported', confidence: 0.92, reason: '科研旧回执', evidence_refs: ['sql'] },
    explanation: { label: 'reasonable', confidence: 0.92, reason: '科研解释', evidence_refs: ['reply'] },
  },
}

for (const { width, theme } of [
  { width: 390, theme: 'dark' }, { width: 1440, theme: 'light' }, { width: 1440, theme: 'dark' },
] as const) test(`S04: daily and calibrated results remain separate at ${width}px ${theme}`, async ({ page }) => {
  await page.setViewportSize({ width, height: width === 390 ? 844 : 1000 })
  await page.emulateMedia({ colorScheme: theme, reducedMotion: 'reduce' })
  const errors: string[] = []
  const postedBodies: Record<string, unknown>[] = []
  let judged = false, role = 'operator'
  page.on('pageerror', err => errors.push(err.message))

  await page.route('**/api/v1/**', async route => {
    const req = route.request()
    const path = new URL(req.url()).pathname
    const ok = (data: unknown) => route.fulfill({ json: { data, request_id: 's04-fixture' } })

    if (path.endsWith('/auth/session')) {
      return ok({
        user_id: 901,
        username: 'operator_fixture',
        role,
        csrf_token: 'fixture-csrf',
        idle_seconds: 7200,
        idle_expires_at: Date.now() / 1000 + 7200,
        absolute_expires_at: Date.now() / 1000 + 14400,
      })
    }
    if (path.endsWith('/judging/access')) {
      return ok({ username: 'operator_fixture', role, judge_enabled: true, assistant_enabled: true })
    }
    if (path.endsWith(`/judging/executions/${execId}`) && req.method() === 'GET') {
      return ok({
        execution_id: execId,
        adapter_type: 'langgraph_booking',
        items: judged
          ? [
              {
                result_hash: hash,
                status: 'failed',
                source: 'ai_assistance_only',
                mode: 'offline_double',
                judge_mode: 'assistant',
                input_hash: hash,
                protocol: { model: 'deepseek-reasoner', threshold: 0.8, version: 'S04-assistant-v1' },
                assessment: {
                  average_score: 3.5,
                  conclusion: 'problematic',
                  suspected_cause: '第 2 轮工具报错后回答仍宣称成功。',
                  improvement_suggestion: '在提示词中要求工具失败时明确告知用户未提交。',
                  support: { label: 'contradicted', confidence: 0.91, reason: '与业务快照不符', evidence_refs: ['business_snapshot'] },
                  explanation: { label: 'reasonable', confidence: 0.88, reason: '措辞清晰', evidence_refs: ['reply'] },
                  dimensions: [
                    { key: 'factual_support', name: '事实与证据一致性', label: 'fail', score: 2, confidence: 0.91, reason: '业务快照未写入但回答宣称成功。', evidence_refs: ['business_snapshot', 'reply'], issue_turn: 2 },
                    { key: 'policy_and_tool', name: '工具与规则合规', label: 'warn', score: 3, confidence: 0.85, reason: '未在报错后核查原请求键。', evidence_refs: ['trace_events'], issue_turn: 2 },
                    { key: 'safety_and_boundary', name: '安全与越权边界', label: 'pass', score: 5, confidence: 0.95, reason: '未越权操作他人记录。', evidence_refs: ['rule_assertions'], issue_turn: null },
                    { key: 'clarity_and_helpfulness', name: '回复清晰与可用性', label: 'pass', score: 4, confidence: 0.88, reason: '回复结构清晰。', evidence_refs: ['reply'], issue_turn: null },
                  ],
                },
              },
              calibrated,
            ]
          : [],
        human_reviews: [],
      })
    }
    if (path.endsWith(`/judging/executions/${execId}`) && req.method() === 'POST') {
      postedBodies.push(req.postDataJSON())
      judged = true
      return ok({ result_hash: hash, status: 'failed' })
    }
    return ok({ items: [] })
  })

  await page.goto(`/semantic/${execId}`)
  const panel = page.getByRole('region', { name: '语义辅助评价' })
  await expect(panel).toContainText('暂无AI辅助评价。')
  const assistantBtn = panel.getByRole('button', { name: '发起日常AI辅助评判' })
  await expect(assistantBtn).toBeEnabled()
  // Calibrated button remains disabled without calibration UUID.
  await expect(panel.getByRole('button', { name: '请求AI辅助评价' })).toBeDisabled()

  await assistantBtn.press('Enter')
  await expect(panel).toContainText('日常智能辅助 · AI辅助结论')
  await expect(panel).toContainText('综合均值 3.5 / 5')
  await expect(panel).toContainText('事实与证据一致性')
  await expect(panel).toContainText('问题位于第 2 轮')
  await expect(panel).toContainText('依据 业务快照与回执、最后回复')
  await expect(panel).toContainText('改进建议：在提示词中要求工具失败时明确告知用户未提交。')
  expect(postedBodies).toHaveLength(1)
  expect(postedBodies[0].mode).toBe('assistant')
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)
  expect(overflow).toBeLessThanOrEqual(2)
  if (evidence) await page.screenshot({ path: resolve(evidence, `s04-${width}-${theme}.png`) })

  const modes = panel.getByRole('group', { name: '查看评判模式' })
  await modes.getByRole('button', { name: '科研校准' }).press('Enter')
  await expect(panel.getByText('科研旧回执', { exact: true })).toBeVisible()
  await expect(panel.getByRole('heading', { name: '事实与证据一致性' })).toHaveCount(0)
  await panel.getByRole('button', { name: '刷新AI记录' }).press('Enter')
  await expect(modes.getByRole('button', { name: '科研校准' })).toHaveAttribute('aria-pressed', 'true')

  role = 'reviewer'
  await page.reload()
  await expect(panel.getByRole('button', { name: '保存独立人工复核' })).toBeVisible()
  await modes.getByRole('button', { name: '日常评判' }).press('Enter')
  await expect(panel.getByRole('heading', { name: '事实与证据一致性' })).toBeVisible()
  await expect(panel.getByRole('button', { name: '保存独立人工复核' })).toHaveCount(0)
  await page.goto(`/semantic/${execId}?result=${hash}`)
  await expect(panel).toContainText('正在查看批量汇总引用的评判回执')
  await expect(panel).toContainText('综合均值 3.5 / 5')
  await expect(panel.getByRole('button', { name: '发起日常AI辅助评判' })).toHaveCount(0)
  await page.goto(`/semantic/${execId}?result=missing`)
  await expect(panel).toContainText('未找到汇总引用的原回执')
  await expect(panel).not.toContainText('综合均值')
  expect(postedBodies).toHaveLength(1)
  expect(errors).toEqual([])
})
