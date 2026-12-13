import type { ExternalFault } from './workbench'
import type { ReportAssertion } from './reports'

const externalConditions: Record<string, string> = { target_version_id: '对象版本', target_config: '对象配置', credential_generation: '个人模型凭据版本', repetitions: '重复次数', seed: '种子', limits: '运行限制', evaluation: '判定器', cases: '用例修订', budget: '预算', fault_design: '正常组和故障组', execution_pair: '配对执行' }

export function externalConditionLabel(key: string) {
  return externalConditions[key] ?? key
}

export const simulatedFaultLabels: Record<string, string> = {
  simulated_429: '已模拟 HTTP 429 限流 · 未发送',
  simulated_503: '已模拟 HTTP 503 服务不可用 · 未发送',
  simulated_timeout: '已模拟回执超时',
  simulated_truncated: '已模拟响应截断',
  hosted_simulated_429: '已模拟 HTTP 429 限流 · 未调用模型',
  hosted_simulated_503: '已模拟 HTTP 503 服务不可用 · 未调用模型',
  hosted_simulated_timeout: '已模拟响应超时 · 未调用模型',
  hosted_simulated_truncated: '已模拟响应截断 · 保留实际调用用量',
}

export interface ExternalFaultPair {
  schema: 'external-fault-pair-v1'
  normal_run: string
  fault_run: string
  fault: ExternalFault | null
  fault_turn?: number | null
  conditions_match: boolean
  differences: string[]
  pairs: { case_key: string; repeat_no: number; normal: ExternalFaultSide; fault: ExternalFaultSide }[]
}

interface ExternalFaultSide {
  execution: string
  status: string
  transport: string | null
  transport_kind?: string | null
  fault_turn?: number | null
  fault_observed: boolean | null
  evidence_complete: boolean
  checks: { key: string; metric: string; verdict: string; reason: string; actual: unknown }[]
}

export interface FaultSide {
  execution_id: string; case_key: string; status: string; gateway_mode: string
  evidence_complete: boolean; outcome: string; goal_met: boolean | null
  fault: { state: string; receipts: Record<string, unknown>[] }
  sql_before: Record<string, unknown>[] | null; sql_after: Record<string, unknown>[] | null
  rule_verdict: string; assertions: ReportAssertion[]
  original_request_lookups: string[]; same_key_retries: string[]; different_key_attempts: string[]
  actions: { event_id: string; order: number; tool: string; arguments: unknown }[]
  final_answer: string | null; timing: unknown
  usage: { observed_calls: number; unknown_calls: number; estimated_microusd: number | null; unknown_reservation_microusd: number }
}
export interface FaultComparison {
  schema: string; normal_run: string; fault_run: string; conditions_match: boolean
  domain?: 'refund'
  checks: { condition: string; status: string; left: unknown; right: unknown }[]
  pairs: { case_key: string; repeat_no: number; comparable: boolean; complete_pair: boolean; checks: unknown; protocol: unknown; normal: FaultSide; fault: FaultSide }[]
  summary: { paired: number; complete: number; unpaired: number; triggered: number; outcomes: Record<string, number> }
  run_elapsed_seconds?: { normal: number | null; fault: number | null }
  boundary: string; read_only: boolean
}
