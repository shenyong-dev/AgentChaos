export interface CaseAccess { username: string; role: 'operator' | 'reviewer' | 'admin'; generation_enabled: boolean }
export type GenerationTarget = 'booking' | 'refund' | 'external' | 'hosted'
export interface GenerationTargetOption {
  target_kind: GenerationTarget
  target_id: number | null
  name: string
  adapter_type: string
  profiles: { key: string; label: string }[]
}
export interface CandidateValue {
  profile: string
  title: string
  rationale: string
  category?: string
  turns: { user: string }[]
  assertions: Record<string, unknown>[]
  task_goal?: Record<string, unknown> | null
}
export interface CandidateItem {
  id: number; candidate_hash: string; raw: unknown; status: string
  schema_errors: { location: (string | number)[]; type: string }[]
  validation: {
    issues: string[]
    warnings?: string[]
    expected_fixture?: {
      final?: Record<string, unknown>
      expected_count?: number
      instruction?: string
      adapter_type?: string
    }
  } | null
  duplicates: number[]
  recheck: { status: string; validation: CandidateItem['validation']; duplicates: number[]; checker_hash: string }
  review: { decision: string; reviewer_username: string; reviewed_at: string; note: string; changed_fields: string[]; approved_case_revision_id: number | null } | null
  case_revisions: { id: number; revision: number; status: string; content_hash: string; candidate: CandidateValue }[]
}
export interface Generation {
  generation_id: string; status: string; mode: string; manifest_hash: string
  target?: GenerationTarget
  manifest: {
    target?: GenerationTarget
    target_id?: number
    adapter_type?: string
    reference_clock: string
    model: string
    role: string
    rules_hash: string
    limits: Record<string, number>
    business_context?: string
    defect_or_execution_context?: { source?: string; defect_key?: string; execution_id?: string; case_key?: string }
    target_profile?: { name?: string; adapter_type?: string }
    reduction?: { plan_id: string; variant: number; proof_hash: string; defect_key: string }
  }
  candidates: CandidateItem[]
  failure?: { code: string; message: string } | null
  result: { error: string | null; requested: number; attempts: { attempt: number; outcome: string }[]; ledger: Record<string, number> } | null
  metrics: { received: number; valid_before_review: number; valid_rate: number | null; reviewed: number; edited: number; counts: Record<string, number> }
  evidence: { id: number; kind: string; phase: string; sha256: string }[]
}
