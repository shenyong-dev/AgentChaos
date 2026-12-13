import { moduleIcons } from './icons'

export const reportViews = [
  { id: 'report', label: '运行报告', icon: moduleIcons.report },
  { id: 'defects', label: '缺陷复核', icon: moduleIcons.defects },
  { id: 'compare', label: '运行比较', icon: moduleIcons.compare },
  { id: 'research', label: '案例与实证', icon: moduleIcons.research },
] as const

export const agentManagement = { path: '/agents', label: 'Agent 管理', hint: '接入外部 Agent 或创建自己的 Agent', icon: moduleIcons.agents }
export const agentPages = {
  external: { path: '/external-agents', label: '外部接入', hint: '接入外部 Agent、Dify、通用 HTTP 和共享服务', icon: moduleIcons.external },
  hosted: { path: '/hosted-agents', label: '自建 Agent', hint: '连接个人模型并创建 Agent', icon: moduleIcons.hosted },
} as const
export const agentVersions = { path: '/targets', label: '对象与版本', hint: '核对内置、外部与自建 Agent 的冻结版本与配置', icon: moduleIcons.targets }
export const agentSections = [agentPages.external, agentPages.hosted] as const

export const navigationGroups = [
  { label: '工作区', items: [
    { path: '/workspace', label: '项目概览', hint: '查看运行概况与实验起点', icon: moduleIcons.workspace },
    agentVersions,
    agentManagement,
    { path: '/library', label: '开发用例库', hint: '查找已审核的用例和预期', icon: moduleIcons.library },
    { path: '/workbench', label: '测试工作台', hint: '配置实验并跟进执行', icon: moduleIcons.workbench },
    { path: '/interactive', label: 'Agent 测试', hint: '平台 Agent 与自建 Agent 的对话测试', icon: moduleIcons.agentTest },
  ] },
  { label: '质量与审阅', items: [
    { path: '/cases', label: 'AI生成与审核', hint: '查看候选并逐条审核', icon: moduleIcons.candidates },
    { path: '/judging', label: '辅助评价与校准', hint: '查看独立标签与评价分歧', icon: moduleIcons.judging },
    { path: '/reports', label: '缺陷与报告', hint: '复核缺陷、对比并导出报告', icon: moduleIcons.reports },
  ] },
  { label: '管理', items: [{ path: '/environment', label: '工程环境', hint: '检查服务与模型角色配置', icon: moduleIcons.environment }] },
]

export function accessible(path: string, role?: string) {
  const group = navigationPath(path)
  if (group === '/admin') return role === 'admin'
  if (path.toLowerCase().replace(/\/$/, '') === agentPages.hosted.path) return ['admin', 'operator', 'user'].includes(role ?? '')
  if (role === 'user') return path === '/reports' || ['/workspace', '/library', '/interactive', '/workbench', agentManagement.path, agentVersions.path].includes(group)
  return true
}
export function groupsFor(role?: string) {
  const groups = navigationGroups.map(group => ({ ...group, items: group.items.filter(item => accessible(item.path, role)) })).filter(group => group.items.length)
  if (role === 'user') {
    const reports = groups.find(group => group.label === '质量与审阅')
    if (reports) { reports.label = '结果'; reports.items = reports.items.map(item => ({ ...item, label: '运行报告', hint: '查看、比较和导出我的测试报告', icon: moduleIcons.report })) }
  }
  if (role === 'admin') groups.find(group => group.label === '管理')?.items.push({ path: '/admin', label: '平台管理', hint: '管理账号、登录会话和全站运行', icon: moduleIcons.admin })
  return groups
}

export function navigationPath(path: string) {
  const normalized = path.toLowerCase().replace(/\/$/, '')
  if ([agentManagement.path, ...agentSections.map(page => page.path)].includes(normalized)) return agentManagement.path
  if (normalized === agentVersions.path) return agentVersions.path
  if (path.startsWith('/reports/')) return '/reports'
  if (path.startsWith('/runs')) return '/workbench'
  if (path.startsWith('/semantic') || path.startsWith('/judging')) return '/judging'
  if (path.startsWith('/cases')) return '/cases'
  if (path.startsWith('/interactive')) return '/interactive'
  return path
}

export function pageTitle(path: string, role?: string) {
  if (path === '/reports' && role === 'user') return '运行报告'
  if (path === '/admin') return '平台管理'
  if (path.toLowerCase().replace(/\/$/, '') === agentVersions.path) return agentVersions.label
  if (navigationPath(path) === agentManagement.path) return agentManagement.label
  if (path.startsWith('/reports/')) return '缺陷与报告'
  if (path.startsWith('/runs') || path === '/workbench') return '测试工作台'
  if (path.startsWith('/judging') || path.startsWith('/semantic')) return '辅助评价与校准'
  if (path.startsWith('/cases')) return 'AI生成与审核'
  if (path.startsWith('/interactive')) return 'Agent 测试'
  return ({ '/library': '开发用例库', '/environment': '工程环境', '/reports': '缺陷与报告' } as Record<string,string>)[path] ?? '项目概览'
}
