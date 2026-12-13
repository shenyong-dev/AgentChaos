import { expect, test } from '@playwright/test'

const runId = '11111111-1111-4111-8111-111111111111'
const execId = '22222222-2222-4222-8222-222222222222'
const jobId = '33333333-3333-4333-8333-333333333333'
const peerId = '55555555-5555-4555-8555-555555555555'
const resumedId = '66666666-6666-4666-8666-666666666666'

for (const cfg of [
  { name: '1440px light', width: 1440, height: 900, theme: 'light' },
  { name: '390px dark', width: 390, height: 844, theme: 'dark' },
]) {
  test(`S02/S04 follow-ups: proactive alerts, Markdown citations, and async batch AI judge at ${cfg.name}`, async ({ page }) => {
    await page.setViewportSize({ width: cfg.width, height: cfg.height })
    await page.addInitScript(theme => localStorage.setItem('agentchaos.theme', theme), cfg.theme)

    let jobPollCount = 0
    let resumedPollCount = 0
    const errors: Error[] = []
    page.on('pageerror', error => errors.push(error))
    const submissions: Array<{ request_id: string; only_failed: boolean; after_execution_id?: string | null }> = []
    let job: Record<string, unknown> | null = null
    const summary = (finished: boolean) => ({
      run_id: runId,
      rubric_hash: 'r'.repeat(64),
      total_executions: 2,
      judged_executions: finished ? 2 : 1,
      verdict_counts: { passed: 1, failed: finished ? 1 : 0 },
      dimension_averages: finished
        ? [{ key: 'fact_consistency', name: '事实与证据一致性', average_score: 4.5, count: 2 }]
        : [],
      findings: [],
      items: [{ execution_id: execId, result_hash: 'a'.repeat(64) }],
      confidence_threshold: 0.8,
      dimension_quality: [{ key: 'policy', name: '工具合规', insufficient: [execId], low_confidence: [] }],
      boundary: 'AI 辅助评判汇总不替代客观规则结论与人工复核。',
    })
    const partial = {
      status: 'partial', processed: 0, remaining: 1,
      errors: [{ execution_id: execId, code: 'judge_budget_unavailable', message: '当前额度已用完。' }],
    }

    await page.route('**/api/v1/**', async route => {
      const req = route.request()
      const url = new URL(req.url())
      const path = url.pathname
      const ok = (data: unknown, status = 200) =>
        route.fulfill({ status, json: { data, request_id: 's02-s04-fixture' } })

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
      if (path.endsWith('/copilot/access')) {
        return ok({
          enabled: true,
          tasks_enabled: true,
          web_search: true,
          stream: false,
          durable_sessions: false,
          reason: '',
          budget: {},
          configuration: { config_hash: 'a'.repeat(64), model: 'deepseek-chat' },
          limits: { turn_calls: 6, session_calls: 12, session_microusd: 100000 },
        })
      }
      if (path.endsWith('/copilot/alerts')) {
        return ok({
          items: [
            {
              id: `failed:${runId}`,
              severity: 'danger',
              kind: 'run_failures',
              title: '最近运行 11111111 有 1/2 条未通过',
              detail: '可以让小狐狸聚合失败断言与轨迹定位根因。',
              route: `/runs/${runId}`,
              suggested_question: `请聚合分析运行 ${runId} 的失败断言`,
            },
          ],
          checked_at: new Date().toISOString(),
        })
      }
      if (path.endsWith('/copilot/sessions') && req.method() === 'POST') {
        return ok({
          session_id: '44444444-4444-4444-8444-444444444444',
          context_hash: 'b'.repeat(64),
          configuration_hash: 'a'.repeat(64),
        })
      }
      if (path.includes('/copilot/sessions/') && path.endsWith('/messages') && req.method() === 'POST') {
        const body = req.postDataJSON()
        const srcId = 'compare_two_runs:abc123'
        return ok({
          request_id: body.request_id,
          session_id: '44444444-4444-4444-8444-444444444444',
          context_hash: 'b'.repeat(64),
          question: body.question,
          status: 'completed',
          mode: 'ai',
          answer: {
            facts: [
              {
                text: '用例 **T13-N001** 在 `confirm_booking` 阶段失败，详见 [1] [1]。其他编号 [2]。',
                citations: [srcId, srcId],
              },
            ],
            possible_causes: [],
            missing_evidence: [],
            next_steps: [{ text: '请核对编号 [1] 和出处。', citations: ['analyze_run_failures:other'] }],
            action_ids: [],
            certainty: 'limited',
          },
          sources: [
            {
              source_id: 'analyze_run_failures:other',
              title: '开发运行 · 失败模式聚合',
              tool: 'analyze_run_failures',
              locator: { kind: 'run', id: runId },
              content: {
                executions_sampled: 2,
                non_passed_assertions: [
                  { assertion_key: 'case:001', verdict: 'failed', count: 1 },
                  { assertion_key: 'reply', verdict: 'inconclusive', count: 1 },
                ],
              },
              content_hash: 'd'.repeat(64),
              observed_at: new Date().toISOString(),
              expires_at: new Date(Date.now() + 300_000).toISOString(),
            },
            {
              source_id: srcId,
              title: '跨运行对比 · 11111111 vs 55555555',
              tool: 'compare_two_runs',
              content: { regressed: 1, delta_pp: -50 },
              content_hash: 'c'.repeat(64),
              observed_at: new Date().toISOString(),
              expires_at: new Date(Date.now() + 300_000).toISOString(),
              locator: { kind: 'run_comparison', id: runId, right_id: peerId },
            },
          ],
          trace: [{ tool: 'compare_two_runs', label: '对比两次开发运行', source_id: srcId, status: 'read' }],
          calls: [],
        })
      }
      if (path.endsWith(`/runs/${runId}/snapshot`)) {
        return ok({
          run_id: runId,
          status: 'completed',
          cursor: 'c1',
          created_at: new Date().toISOString(),
          manifest_hash: 'm'.repeat(64),
          manifest: {
            adapter_type: 'langgraph_booking',
            target_version_id: 1,
            cases: [
              {
                case_revision_id: 1,
                content: {
                  case_key: 'T13-N001',
                  dataset_split: 'dev',
                  turns: [{ user: '帮我预约 A101' }],
                },
              },
            ],
          },
          budget: {},
          executions: [
            {
              execution_id: execId,
              case_revision_id: 1,
              case_key: 'T13-N001',
              repeat_no: 1,
              attempt: 1,
              status: 'failed',
              timing: { gateway_mode: 'real_provider' },
              before: [],
              after: [],
            },
          ],
        })
      }
      if (path.endsWith(`/runs/${runId}/events`)) {
        return ok({ items: [], has_more: false, next_cursor: '' })
      }
      if (path.endsWith(`/judging/runs/${runId}/assistant-summary`)) {
        if (job?.status === 'completed') {
          return ok({ ...summary(true), verdict_counts: { passed: 1, inconclusive: 1 },
            latest_job: { ...job, summary: summary(false) } })
        }
        return ok({ ...summary(false), latest_job: job })
      }
      if (path.endsWith(`/judging/runs/${runId}/assistant-evaluate/async`) && req.method() === 'POST') {
        const body = req.postDataJSON()
        submissions.push(body)
        job = {
          ...body, job_id: submissions.length <= 2 ? jobId : resumedId, run_id: runId,
          status: 'queued', uses_default_rubric: true, after_execution_id: null,
          can_retry: submissions.length === 1, total: 1, processed: 0, completed: 0,
          remaining: 1, errors: [], next_after_execution_id: null, summary: null,
        }
        if (submissions.length === 1) {
          return route.fulfill({ status: 503, json: { error: { message: '未收到队列确认。' } } })
        }
        return ok(job, 202)
      }
      if (path.endsWith(`/judging/runs/${runId}/assistant-jobs/${jobId}`)) {
        jobPollCount++
        if (submissions.length === 1) return ok(job)
        if (jobPollCount === 1) {
          return route.fulfill({ status: 503, json: { error: { message: '读取进度暂时失败。' } } })
        }
        job = { ...job, ...partial }
        return ok(job)
      }
      if (path.endsWith(`/judging/runs/${runId}/assistant-jobs/${resumedId}`)) {
        job = { ...job, status: 'completed', processed: 1, completed: 1, remaining: 0, summary: summary(true) }
        if (++resumedPollCount === 1) {
          return route.fulfill({ status: 503, json: { error: { message: '续评状态暂不可用。' } } })
        }
        return ok(job)
      }
      if (path.includes('/copilot/runs/') && path.endsWith('/analysis')) {
        return ok({
          evidence: {
            status: 'failed',
            task_outcome: 'unknown',
            complete: true,
            business: { kind: 'booking', before: 0, after: 0 },
            rules: [],
            gaps: [],
            frozen_expectations: [],
          },
          evidence_hash: 'e'.repeat(64),
          enabled: false,
          reason: '离线替身',
          turn: null,
        })
      }
      if (path.includes('/retrospective')) {
        return ok({ enabled: false, reason: '离线替身', latest: null })
      }
      return ok({ items: [], has_more: false, next_cursor: null })
    })

    // 1. Open EvidencePage -> AI Analysis tab -> trigger async batch AI judge
    await page.clock.install()
    await page.goto(`/runs/${runId}?view=analysis`)
    await expect(page.getByText('整批 AI 辅助评判')).toBeVisible()
    await expect(page.getByText('已评判 1 / 2 条执行')).toBeVisible()
    await page.getByRole('button', { name: '发起整批 AI 评判' }).click()
    await expect(page.getByText('未收到队列确认。')).toBeVisible()
    await page.reload()
    await page.getByRole('button', { name: '重新提交原任务' }).click()
    await expect(page.getByText('读取进度暂时失败。')).toBeVisible()
    await expect(page.getByText('当前额度已用完。')).toBeVisible()
    await expect(page.getByRole('button', { name: '继续评判剩余项（1）' })).toBeEnabled()
    await page.getByRole('checkbox', { name: '仅评判失败用例' }).uncheck()
    await page.getByRole('button', { name: '继续评判剩余项（1）' }).click()
    await expect(page.getByText('续评状态暂不可用。')).toBeVisible()
    const batch = page.getByRole('region', { name: '整批 AI 辅助评判' })
    await batch.getByRole('button', { name: '刷新状态' }).click()
    await expect(page.getByText('已完成')).toBeVisible()
    await expect(page.getByText('仅失败用例', { exact: true })).toBeVisible()
    await expect(page.getByText('待核对 1 条')).toBeVisible()
    await page.clock.fastForward(3500)
    expect(resumedPollCount).toBe(1)
    await expect(page.getByText('待核对 1 条')).toBeVisible()
    await expect(page.getByText('事实与证据一致性')).toBeVisible()
    await batch.locator('summary').press('Enter')
    await expect(batch.getByText('工具合规 · 证据不足 1 条')).toBeVisible()
    await expect(batch.getByRole('link', { name: /查看执行/ })).toHaveAttribute('href', `/semantic/${execId}?result=${'a'.repeat(64)}`)
    expect(submissions).toHaveLength(3)
    expect(submissions[1].request_id).toBe(submissions[0].request_id)
    expect(submissions[2]).toMatchObject({ only_failed: true, after_execution_id: null })
    expect(submissions[2].request_id).not.toBe(submissions[0].request_id)
    await page.reload()
    await expect(page.getByText('已评判 2 / 2 条执行')).toBeVisible()
    await expect(page.getByText('待核对 1 条')).toBeVisible()
    expect(submissions).toHaveLength(3)

    // 2. Open Little Fox -> see proactive alert -> prefill -> send -> see bold/code & clickable [1] citation
    await page.getByRole('button', { name: '打开测试助手' }).click()
    await expect(page.getByText('最近运行 11111111 有 1/2 条未通过')).toBeVisible()
    await page.getByRole('button', { name: '让小狐狸分析' }).click()
    await expect(page.locator('#copilot-question')).toHaveValue(`请聚合分析运行 ${runId} 的失败断言`)
    await page.getByRole('button', { name: '发送给小狐狸' }).click()
    await expect(page.locator('.copilot-statement strong', { hasText: 'T13-N001' })).toBeVisible()
    await expect(page.locator('.copilot-inline-code', { hasText: 'confirm_booking' })).toBeVisible()
    const fact = page.locator('[data-section=facts] .copilot-statement')
    const citation = fact.getByRole('button', { name: '查看引用：跨运行对比 · 11111111 vs 55555555' })
    await expect(fact.locator('.copilot-citation')).toHaveCount(1)
    await expect(citation).toHaveText('[1]')
    await expect(fact).toContainText('其他编号 [2]。')
    await expect(page.locator('[data-section=next_steps] .copilot-citation')).toHaveText('[2]')
    await citation.press('Enter')
    await expect(page.getByRole('heading', { name: '跨运行对比 · 11111111 vs 55555555' })).toBeVisible()
    const original = page.getByRole('link', { name: '打开原记录' })
    await expect(original).toHaveAttribute('href', `/reports?tab=compare&mode=version&run=${runId}&peer=${peerId}`)
    await page.keyboard.press('Escape')
    await expect(citation).toBeFocused()
    await page.locator('[data-section=next_steps] .copilot-citation').click()
    const evidence = page.getByRole('region', { name: '引用证据' })
    await expect(evidence).toContainText('已查看 2 次执行')
    await expect(evidence).toContainText('未通过 · 1 次')
    await expect(evidence).toContainText('证据不足 · 1 次')
    await expect(original).toHaveAttribute('href', '/runs/' + runId)
    await evidence.getByText('查看原始数据').click()
    await expect(evidence.locator('pre')).toContainText('case:001')
    await page.keyboard.press('Escape')
    const followup = '哪些条件会影响这次对比？'
    await page.getByRole('button', { name: followup }).click()
    await expect(page.locator('#copilot-question')).toHaveValue(followup)
    await expect(page.locator('#copilot-question')).toBeFocused()

    // Zero horizontal overflow
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true)
    expect(errors).toEqual([])
  })
}
