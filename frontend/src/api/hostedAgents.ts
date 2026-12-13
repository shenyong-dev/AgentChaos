import { sessionFetch } from './session'

export interface ModelOperator {
  id: string; label: string; origin: string; endpoint?: string; custom_endpoint?: boolean
}
export const HOSTED_OPERATORS: ModelOperator[] = [
  { id: 'deepseek', label: 'DeepSeek', origin: 'api.deepseek.com', endpoint: 'https://api.deepseek.com' },
  { id: 'openai', label: 'OpenAI', origin: 'api.openai.com', endpoint: 'https://api.openai.com/v1' },
  { id: 'anthropic', label: 'Claude', origin: 'api.anthropic.com', endpoint: 'https://api.anthropic.com/v1' },
  { id: 'gemini', label: 'Gemini', origin: 'generativelanguage.googleapis.com', endpoint: 'https://generativelanguage.googleapis.com/v1beta/openai' },
  { id: 'dashscope', label: '阿里云百炼', origin: 'dashscope.aliyuncs.com', endpoint: 'https://dashscope.aliyuncs.com/compatible-mode/v1' },
  { id: 'moonshot', label: 'Moonshot', origin: 'api.moonshot.cn', endpoint: 'https://api.moonshot.cn/v1' },
  { id: 'zhipu', label: '智谱 GLM', origin: 'open.bigmodel.cn', endpoint: 'https://open.bigmodel.cn/api/paas/v4' },
  { id: 'volcengine', label: '火山方舟', origin: 'ark.cn-beijing.volces.com', endpoint: 'https://ark.cn-beijing.volces.com/api/v3' },
  { id: 'siliconflow', label: '硅基流动', origin: 'api.siliconflow.cn', endpoint: 'https://api.siliconflow.cn/v1' },
  { id: 'custom', label: '自定义 OpenAI 兼容', origin: '自定义地址', endpoint: '', custom_endpoint: true },
]
export interface ModelConnection {
  connected: boolean; provider: string; generation: number; key_suffix: string | null; models: string[]
  catalog?: 'discovered' | 'manual' | 'unconfigured'
  base_url?: string | null; label?: string | null
}
export interface KnowledgeSnippet { id: string; title: string; content: string }
export interface MockTool {
  name: string; description: string
  parameters_schema: Record<string, unknown>
  mock_response: unknown
}
export interface HostedVersion {
  id: number; target_id: number; version_no: number; name: string; adapter_type: string
  config_hash: string; model: string; provider?: string; base_url?: string | null
  temperature: number | null; max_output_tokens: number; runnable: boolean
  prompt_preview?: string; knowledge_count?: number; tools_count?: number
  system_prompt?: string; knowledge_snippets?: KnowledgeSnippet[]; mock_tools?: MockTool[]
}
export interface HostedOverview {
  connection: ModelConnection; connections?: ModelConnection[]
  operators: ModelOperator[]; versions: HostedVersion[]; vault_ready: boolean
  dev_direct_enabled?: boolean
}
export interface HostedToolCall {
  id: string; name: string; arguments: Record<string, unknown>
  mock_response: unknown; fault_injected?: boolean
}
export interface HostedTurn {
  request_id: string; user: string; reply?: string; created_at: string
  status: 'pending' | 'received' | 'failed' | 'unknown'; code?: string; finish?: 'stop' | 'length'
  not_sent?: boolean; simulated_fault?: string
  provider_requests?: number; unreported_calls?: number
  retrieved_ids?: string[]; tool_calls?: HostedToolCall[]
  accounted_tokens: number; usage: { input_tokens: number; output_tokens: number } | null
}
export interface HostedChat { id: string; version_id: number; turns: HostedTurn[]; created_at: string }
export interface HostedHistory {
  id: string; version_id: number; title: string; created_at: string; status: HostedTurn['status']
}
export interface HostedCase { id: number; title: string; case_key: string; content_hash: string; version_id: number; turns: number }

export class PrivateRequestError extends Error {
  constructor(message: string, readonly status: number, readonly code?: string) { super(message) }
}
export async function privateRequest<T>(path: string, body?: unknown, method = body === undefined ? 'GET' : 'POST'): Promise<T> {
  const response = await sessionFetch('/api/v1' + path, {
    method, signal: AbortSignal.timeout(body === undefined ? 15000 : 55000),
    headers: body === undefined ? undefined : { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  const value = await response.json()
  if (!response.ok) throw new PrivateRequestError(value.error?.message ?? '操作未完成。', response.status, value.error?.code)
  return value.data as T
}

export function hostedRequest<T>(path = '', body?: unknown, method?: string) {
  return privateRequest<T>('/hosted-agents' + path, body, method)
}
export const HOSTED_MODEL_ID = /^[A-Za-z0-9][A-Za-z0-9._:/-]{0,79}$/
export function supportsHostedTemperature(provider: string, model: string) {
  return provider !== 'anthropic' && !(provider === 'openai' && /^(?:gpt-[56](?:[.-]|$)|o[1-9](?:-|$))/.test(model))
}
export function saveHostedConnection(
  provider: string,
  apiKey: string,
  generation: number,
  extra?: { base_url?: string; label?: string },
) {
  const payload: Record<string, unknown> = {
    provider,
    api_key: apiKey.trim(),
    expected_generation: generation,
  }
  if (extra?.base_url?.trim()) payload.base_url = extra.base_url.trim()
  if (extra?.label?.trim()) payload.label = extra.label.trim()
  return hostedRequest<ModelConnection>('/connection', payload, 'PUT')
}
export function archiveHostedTarget(targetId: number) {
  return hostedRequest<{ target_id: number; archived: boolean }>(`/targets/${targetId}`, undefined, 'DELETE')
}
export const hostedStatus: Record<HostedTurn['status'], string> = {
  pending: '等待原回执', received: '已收到回复', failed: '调用失败', unknown: '回执未知',
}
export const hostedErrors: Record<string, string> = {
  hosted_provider_credential: '模型商拒绝了这把密钥。请检查个人模型连接。',
  hosted_provider_funds: '个人模型账户余额不足。',
  hosted_provider_rate: '模型商当前限制调用频率。',
  hosted_provider_rejected: '模型商拒绝了这次请求。请核对模型和输入。',
  hosted_provider_filtered: '模型商过滤了回复。',
  hosted_receipt_unknown: '原请求可能已产生用量。可继续查证原回执。',
  hosted_reply_truncated: '回复达到输出上限。',
  hosted_simulated_429: '故障组已模拟 HTTP 429 限流（未发出真实模型请求）。',
  hosted_simulated_503: '故障组已模拟 HTTP 503 服务不可用（未发出真实模型请求）。',
  hosted_simulated_timeout: '故障组已模拟模型响应超时（未发出真实模型请求）。',
  hosted_simulated_truncated: '故障组已模拟输出截断。',
  hosted_base_url_invalid: '自定义模型地址无效或不符合当前环境安全策略。',
  hosted_target_active_run: '该自建 Agent 仍有进行中的运行，请先结束或取消后再归档。',
  hosted_token_limit: '已达到用量保护上限。',
  hosted_turn_limit: '已达到调用次数或时限。',
  hosted_key_missing: '需要先连接个人模型密钥。',
  hosted_provider_mismatch: '这个版本绑定了另一家模型商。请连接对应账户或发布新版本。',
  hosted_key_changed: '个人密钥已轮换，请重新预检或开始新的会话。',
  hosted_connection_busy: '个人模型连接正在处理另一条原请求。',
  execution_cancelled: '发送前运行已取消。',
  lease_lost: '发送前运行租约已失效。',
}
