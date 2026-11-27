/** 事故复核档案接口封装。
 *
 * 关键可靠性设计：
 * - 每次“留证”在本地为该帧生成并持久化稳定的 Idempotency-Key，
 *   请求收到一半断开后重试仍带同一个键，后端据此返回同一个档案号；
 * - 工作台草稿（原帧/协议/解析结果/档案号/令牌）写入 localStorage，
 *   断网、刷新或“回到原界面”后可以原样续办。
 */
import { request } from './client'

export type AnyResult = Record<string, any>

export interface HttpResult {
  status: number
  body: AnyResult
  /** fetch 层面是否网络失败（请求可能已到达后端并已办理）。 */
  networkError?: boolean
}

const TOKEN_STORE = 'review-archive-idem-tokens'
const DRAFT_STORE = 'review-archive-workbench-draft'

function readTokenMap(): Record<string, string> {
  try {
    return JSON.parse(localStorage.getItem(TOKEN_STORE) || '{}') as Record<string, string>
  } catch {
    return {}
  }
}

/** 取（或首次生成）某一帧对应的稳定幂等令牌。 */
export function frameToken(frameKey: string): string {
  const map = readTokenMap()
  if (!map[frameKey]) {
    const uuid =
      typeof crypto !== 'undefined' && 'randomUUID' in crypto
        ? crypto.randomUUID()
        : `tok-${Date.now()}-${Math.random().toString(16).slice(2)}`
    map[frameKey] = `idem-${uuid}`
    try {
      localStorage.setItem(TOKEN_STORE, JSON.stringify(map))
    } catch {
      /* 隐私模式等场景忽略持久化失败 */
    }
  }
  return map[frameKey]
}

export function saveWorkbenchDraft(draft: AnyResult): void {
  try {
    localStorage.setItem(DRAFT_STORE, JSON.stringify({ ...draft, savedAt: Date.now() }))
  } catch {
    /* ignore */
  }
}

export function loadWorkbenchDraft(): AnyResult | null {
  try {
    const raw = localStorage.getItem(DRAFT_STORE)
    return raw ? (JSON.parse(raw) as AnyResult) : null
  } catch {
    return null
  }
}

export function clearWorkbenchDraft(): void {
  try {
    localStorage.removeItem(DRAFT_STORE)
  } catch {
    /* ignore */
  }
}

async function send(method: string, path: string, body?: AnyResult, idemKey?: string): Promise<HttpResult> {
  const headers: Record<string, string> = { 'Content-Type': 'application/json' }
  if (idemKey) headers['Idempotency-Key'] = idemKey
  let response: Response
  try {
    response = await request(path, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
    })
  } catch (error) {
    // 统一成 networkError 结果，由页面保留现场并提供“重试”。
    return {
      status: 0,
      networkError: true,
      body: { ok: false, message: error instanceof Error ? error.message : '网络连接中断' },
    }
  }
  let parsed: AnyResult = {}
  try {
    parsed = (await response.json()) as AnyResult
  } catch {
    parsed = { ok: response.ok, message: `服务返回无法解析（HTTP ${response.status}）` }
  }
  return { status: response.status, body: parsed }
}

const BASE = '/api/review-archives'

export const archiveApi = {
  demo: () => send('POST', `${BASE}/demo`),
  applyDemoVersion: (version: 'A' | 'B') =>
    send('POST', `${BASE}/demo/version`, { version }),
  parse: (payload: AnyResult) => send('POST', '/api/msg_decode/parse', payload),
  list: (status?: string) =>
    send('GET', `${BASE}?page=1&size=100${status ? `&status=${encodeURIComponent(status)}` : ''}`),
  drafts: () => send('GET', `${BASE}/drafts`),
  detail: (no: string) => send('GET', `${BASE}/${encodeURIComponent(no)}`),
  createDraft: (payload: AnyResult, idemKey?: string) =>
    send('POST', `${BASE}/drafts`, payload, idemKey),
  seal: (payload: AnyResult, idemKey?: string) =>
    send('POST', `${BASE}/seal`, payload, idemKey),
  confirm: (no: string, payload: AnyResult, idemKey?: string) =>
    send('POST', `${BASE}/${encodeURIComponent(no)}/confirm`, payload, idemKey),
  replay: (no: string) => send('GET', `${BASE}/${encodeURIComponent(no)}/replay`),
  current: (no: string) => send('GET', `${BASE}/${encodeURIComponent(no)}/current`),
  compare: (no: string) => send('GET', `${BASE}/${encodeURIComponent(no)}/compare`),
}
