export const MAX_DIFF_ROWS = 120
export const MAX_DIFF_DEPTH = 6

export type DiffKind = 'added' | 'removed' | 'changed' | 'same' | 'uncompared'
type DiffRow = { path: string; left: string; right: string; kind: DiffKind }
type Container = Record<string, unknown>

function container(value: unknown): Container | undefined {
  return value !== null && typeof value === 'object' ? value as Container : undefined
}

function preview(value: unknown): string {
  if (value === undefined) return '—'
  const object = container(value)
  if (object) {
    const contents = Object.keys(object).length ? '…' : ''
    return Array.isArray(object) ? `[${contents}]` : `{${contents}}`
  }
  if (typeof value === 'string' && value.length > 160) return `${JSON.stringify(value.slice(0, 160))}…`
  return JSON.stringify(value)
}

export function compareFields(left: unknown, right: unknown) {
  const rows: DiffRow[] = []
  let rowLimit = false
  let depthLimit = false

  function visit(l: unknown, r: unknown, path: string, depth: number) {
    if (rows.length >= MAX_DIFF_ROWS) { rowLimit = true; return }
    const a = container(l), b = container(r)
    const group = a ?? b
    const aligned = group && (!a ? l === undefined : !b ? r === undefined : Array.isArray(a) === Array.isArray(b))
    let kind: DiffKind = l === undefined ? 'added' : r === undefined ? 'removed' : l === r ? 'same' : 'changed'
    if (aligned) {
      const keys = [...Object.keys(a ?? {}), ...Object.keys(b ?? {}).filter(key => !a || !Object.hasOwn(a, key))]
      if (keys.length && depth < MAX_DIFF_DEPTH) {
        for (const key of keys) {
          const child = Array.isArray(group) ? `${path}[${key}]` : /^[A-Za-z_$][\w$]*$/.test(key)
            ? `${path ? `${path}.` : ''}${key}` : `${path}[${JSON.stringify(key)}]`
          visit(a && Object.hasOwn(a, key) ? a[key] : undefined, b && Object.hasOwn(b, key) ? b[key] : undefined, child, depth + 1)
          if (rowLimit) break
        }
        return
      }
      if (keys.length) depthLimit = true
      if (a && b) kind = keys.length ? 'uncompared' : 'same'
    }
    rows.push({ path: path || '根值', left: preview(l), right: preview(r), kind })
  }

  const structured = !!(container(left) || container(right))
  if (structured) visit(left, right, '', 0)
  return { structured, rows, rowLimit, depthLimit }
}
