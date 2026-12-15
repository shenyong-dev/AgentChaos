export interface ReportAssertion { id: number; key: string; metric: string; evaluator_kind: string; evaluator_version: string; verdict: string; expected: unknown; actual: unknown; evidence_refs: string[]; reason: string }
export interface ReportExecution { execution_id: string; case_key: string; case_hash: string; status: string; repeat_no: number; attempt: number; gateway_mode: string | null; before: unknown; after: unknown; output?: unknown; error?: unknown; timing?: unknown; assertions: ReportAssertion[]; evidence_integrity: { complete: boolean; issues: string[]; errors: string[] } }
export interface Ratio { numerator: number; denominator: number; rate: number | null; exclusions?: Record<string, number> }
export interface ReportStatistics { planned_executions: number; unique_cases: number; attempts_including_recovery: number; execution_status_counts: Record<string, number>; rule_outcomes: Record<string, number>; reliability: Ratio; task_fulfilment: Ratio; task_outcomes: Record<string, number>; ai_assistance_outcomes: Record<string, number>; usage_records: unknown[]; usage_boundary: string }
export interface Defect { id: number; defect_key: string; target_id: number; first_execution_id: number; category: string; severity: string; status: string; evidence_refs: string[]; review_note: string | null; fixed_version_id: number | null; revision_hash: string; occurrences?: { run_id: string; execution_id: string; target_version_id: number; assertion: ReportAssertion }[]; reviews?: DefectAudit[]; origin?: { run_id: string; execution_id: string; version_id: number; case_key: string } }
export interface RunReport { schema: string; run: { run_id: string; status: string; manifest_hash: string; manifest: Record<string, unknown>; budget: unknown; summary: unknown }; target: { name: string; target_id: number; version_id: number; version_no: number; config_hash: string }; statistics: ReportStatistics; executions: ReportExecution[]; defects: Defect[]; reporter: unknown; knowledge: { available: boolean; frozen: unknown; content: string | null }[]; source_event_count: number; boundary: string }
export interface ReportExport { artifact_id: number; kind: string; sha256: string; bytes: number; expires_at: string; download: string }
export interface RunComparison {
  left_run: string; right_run: string; conditions_match: boolean
  checks: { condition: string; status: string; left: unknown; right: unknown }[]
  paired_executions: {
    case_key: string; repeat_no: number; left_execution: string; right_execution: string
    left_rule: string; right_rule: string; left_eligible?: boolean; right_eligible?: boolean
  }[]
  versions?: Array<{ target_id: number; version_id: number; version_no: number }>
  left_statistics: ReportStatistics; right_statistics: ReportStatistics
  reliability_rate_delta: number | null; target_changes: unknown; boundary: string
}
export interface TrendPoint {
  run_id: string; created_at: string; version_no: number
  reliability: Ratio; task_fulfilment: Ratio
  executions: Array<{
    execution_id: string; case_key: string; repeat_no: number; rule: string; faults: Record<string, string>
  }>
}

export interface DefectAudit { reviewed_at: string; actor_username: string; after: {status: string; fixed_version_id: number | null}; verification?: {run_id: string; execution_id: string} | null }
export interface VerificationAssessment {
  schema: string; defect_key: string; defect_revision_hash: string; eligible: boolean;
  checks: {id: string; passed: boolean; label: string}[];
  original: {run_id: string; execution_id: string; version_id: number; gateway_mode?: string};
  verification: {run_id: string; execution_id: string; version_id: number; gateway_mode?: string};
  comparison: RunComparison | null; boundary: string;
}

export interface RetrospectiveAnchor {
  execution_id: string
  run_id: string
  case_key: string | null
  status: string
  rule_verdict: string
  repeat_no: number
  attempt?: number | null
  side?: 'left' | 'right'
  view?: 'overview' | 'assertions' | 'trace'
  assertion_id?: number
  evaluator_version?: string
  event_id?: string
}

export interface RetrospectiveCluster {
  title: string
  severity: 'high' | 'medium' | 'low'
  category: string
  summary: string
  count: number
  sample_turn: number | null
  execution_ids: string[]
  evidence_refs: string[]
  anchors: RetrospectiveAnchor[]
}

export interface RetrospectiveFix {
  layer: 'prompt' | 'tool' | 'state_machine' | 'test_case' | 'configuration'
  title: string
  recommendation: string
  related_cluster_indices: number[]
  suggested_case_focus?: string | null
}

export interface RetrospectiveResult {
  status: 'completed' | 'error'
  reason?: string
  scope: 'run' | 'compare'
  run_id?: string
  left_run?: string
  right_run?: string
  compare_mode?: 'version' | 'fault'
  headline?: string
  regression_summary?: string
  comparison?: { conditions_match: boolean; paired_samples: number }
  clusters?: RetrospectiveCluster[]
  fixes?: RetrospectiveFix[]
  caveats?: string[]
  coverage?: Record<string, number>
  input_hash: string
  result_hash: string
  mode: string
  source: string
  boundary: string
  created_at: string
  cached?: boolean
}

export interface RetrospectiveLookup {
  item: RetrospectiveResult | null
  stale: boolean
  input_hash: string | null
  pending_request_id?: string | null
}
