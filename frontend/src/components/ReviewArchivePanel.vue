<template>
  <section class="ra-panel" data-testid="review-archive-panel" data-e2e="accident-review-workbench">
    <header class="ra-head">
      <div>
        <h3>事故复核档案 · 解析依据封存与重演</h3>
        <p class="ra-tip">
          一次成功解析的<strong>原帧、字段值、规则版本</strong>会一起冻结封存；协议配置归档或规则改版后，
          档案仍按封存依据历史重演，不会取用生效新规则的偏移。
        </p>
      </div>
      <div class="ra-demo">
        <button class="btn ghost" type="button" data-testid="load-demo-button" @click="loadDemo">
          载入温度对照示例
        </button>
        <button class="btn" type="button" data-testid="demo-version-a" @click="switchDemo('A')">
          发布版本 A（偏移2→12）
        </button>
        <button class="btn" type="button" data-testid="demo-version-b" @click="switchDemo('B')">
          发布版本 B（偏移3→28）
        </button>
      </div>
    </header>

    <!-- 解析区：对应“报文解码详情” -->
    <form class="ra-parse-form" data-testid="decode-form" @submit.prevent="runParse">
      <label class="ra-field">
        <span>协议类型</span>
        <input
          v-model="protocol"
          list="ra-protocol-options"
          data-testid="protocol-type-input"
          data-e2e="parse-protocol"
          placeholder="例如：温度协议 / TEMP"
        />
        <datalist id="ra-protocol-options">
          <option v-for="item in protocolOptions" :key="item" :value="item" />
        </datalist>
      </label>
      <label class="ra-field ra-field-grow">
        <span>历史报文原帧（HEX）</span>
        <textarea
          v-model="rawHex"
          rows="2"
          data-testid="raw-hex-input"
          data-e2e="frame-input"
          placeholder="例如：A55A0C1C（A版偏移2=12，B版偏移3=28）"
        ></textarea>
      </label>
      <div class="ra-parse-actions">
        <button class="btn primary" type="submit" data-testid="parse-button" :disabled="parsing">
          {{ parsing ? '解析中…' : '解析报文' }}
        </button>
      </div>
    </form>
    <p v-if="parseError" class="error-text" data-testid="parse-error">{{ parseError }}</p>

    <!-- 解析结果 / 解码详情 -->
    <div v-if="parseResult" class="ra-parse-result" data-testid="parse-result">
      <div class="ra-value-card">
        <span class="ra-muted">解释值（{{ parseResult['版本'] || parseResult.rule_version || '当前版本' }}）</span>
        <strong data-testid="parsed-value">{{ formatValue(parseResult.parsed_value) }}</strong>
        <span v-if="parseResult['温度'] !== undefined" class="ra-muted">温度：{{ parseResult['温度'] }}</span>
      </div>
      <div class="ra-fields" data-testid="field-values">
        <span v-for="(value, name) in parseResult.field_values || {}" :key="String(name)" class="ra-chip">
          {{ name }} = <b>{{ formatValue(value) }}</b>
        </span>
      </div>
      <details class="ra-details" data-testid="decode-detail">
        <summary>解码详情（偏移 {{ parseResult.field_offset }} / 长度 {{ parseResult.field_length }} /
          {{ parseResult.data_type }} / 规则 {{ parseResult['规则编号'] || parseResult.decode_rule }}）</summary>
        <pre>{{ JSON.stringify(parseResult, null, 2) }}</pre>
      </details>

      <div class="ra-seal-row">
        <input
          v-model="operator"
          class="ra-operator"
          data-testid="operator-input"
          placeholder="封存维护员（可选）"
        />
        <button
          class="btn primary"
          type="button"
          data-testid="seal-archive-button"
          data-e2e="seal-button"
          :disabled="sealing"
          @click="sealArchive"
        >
          {{ sealing ? '封存提交中…' : '封存为事故复核档案' }}
        </button>
        <button
          class="btn"
          type="button"
          data-testid="create-draft-button"
          :disabled="sealing"
          @click="saveDraft"
        >
          暂存留证（稍后办理）
        </button>
        <button
          v-if="networkFailed"
          class="btn primary ra-retry"
          type="button"
          data-testid="retry-seal-button"
          @click="retryLast"
        >
          请求中断，重试（确认同一档案号）
        </button>
      </div>
      <p v-if="sealMessage" class="ra-ok-text" data-testid="seal-message">{{ sealMessage }}</p>
      <p v-if="sealError" class="error-text" data-testid="seal-error">{{ sealError }}</p>
      <div v-if="lastArchiveNo" class="ra-archive-no-line" data-testid="archive-no-line">
        本次档案号：<b data-testid="archive-no">{{ lastArchiveNo }}</b>
        <button class="link" type="button" data-testid="open-last-archive" @click="openDetail(lastArchiveNo)">
          打开档案 / 复演
        </button>
      </div>

      <!-- 版本漂移冲突 -->
      <div v-if="conflict" class="ra-conflict" data-testid="conflict-panel" role="alert">
        <strong>检测到规则版本冲突：</strong>
        <p>{{ conflict.message }}</p>
        <p class="ra-compare-line">
          封存依据版本 <b>{{ conflict.snapshot_version }}</b> → 历史值
          <b data-testid="conflict-historical">{{ formatValue(conflict.historical_value) }}</b>；
          现行版本 <b>{{ conflict.current_version }}</b> → 当前解释
          <b data-testid="conflict-current">{{ formatValue(conflict.current_value) }}</b>。
          不能用新偏移补旧证据。
        </p>
        <button
          class="btn primary"
          type="button"
          data-testid="resolve-snapshot-button"
          @click="resolveWithSnapshot"
        >
          按封存的 A 依据完成（历史重演保持 {{ formatValue(conflict.historical_value) }}）
        </button>
      </div>
    </div>

    <!-- 未完成项 + 档案列表 -->
    <div class="ra-columns">
      <section class="ra-card" data-testid="draft-panel">
        <div class="ra-card-head">
          <h4>未完成留证（断网/离开后可续办）</h4>
          <button class="btn ghost" type="button" data-testid="refresh-drafts" @click="loadDrafts">刷新</button>
        </div>
        <ul class="ra-list" data-testid="draft-list">
          <li v-for="item in drafts" :key="item.archive_no" :data-testid="`draft-item-${item.archive_no}`">
            <span class="ra-no">{{ item.archive_no }}</span>
            <span class="ra-ellipsis">{{ item['原帧'] }} · 版本 {{ item['版本'] }} ·
              值 {{ formatValue(item.parsed_value) }}</span>
            <button
              class="link"
              type="button"
              :data-testid="`continue-draft-${item.archive_no}`"
              @click="continueDraft(item.archive_no)"
            >
              继续办理
            </button>
          </li>
          <li v-if="!drafts.length" class="ra-muted">暂无留证中的未完成项</li>
        </ul>
      </section>

      <section class="ra-card" data-testid="archive-list-panel">
        <div class="ra-card-head">
          <h4>事故复核档案</h4>
          <button class="btn ghost" type="button" data-testid="refresh-archives" @click="loadArchives">刷新</button>
        </div>
        <ul class="ra-list" data-testid="archive-list">
          <li
            v-for="item in archives"
            :key="item.archive_no"
            :data-testid="`archive-row-${item.archive_no}`"
            :data-status="item.status"
          >
            <span class="ra-no" data-testid="archive-list-no">{{ item.archive_no }}</span>
            <span class="ra-tag" :data-sealed="item.status === '已封存'">{{ statusText(item.status) }}</span>
            <span class="ra-ellipsis">
              {{ item['协议类型'] }} · {{ item['原帧'] }} · 版本 {{ item['版本'] }} ·
              封存值 {{ formatValue(item.parsed_value) }}
            </span>
            <button
              class="link"
              type="button"
              :data-testid="`open-archive-${item.archive_no}`"
              @click="openDetail(item.archive_no)"
            >
              打开 / 复演
            </button>
          </li>
          <li v-if="!archives.length" class="ra-muted">还没有事故复核档案</li>
        </ul>
      </section>
    </div>

    <!-- 档案详情：历史重演 vs 当前解释 -->
    <div v-if="detail" class="modal-backdrop" data-testid="archive-detail-modal" @click.self="closeDetail">
      <div class="modal ra-detail-modal" data-testid="archive-detail">
        <h3>
          事故复核档案
          <span data-testid="detail-archive-no" class="ra-no">{{ detail.archive_no || detail['档案号'] }}</span>
        </h3>
        <p class="ra-muted">
          状态 <b data-testid="detail-status">{{ statusText(detail.status) }}</b> ·
          依据版本 <b data-testid="detail-version">{{ detail['版本'] || detail.rule_version }}</b> ·
          原帧 <code data-testid="detail-raw-frame">{{ detail['原帧'] || detail.raw_hex }}</code>
        </p>

        <div class="ra-detail-fields" data-testid="detail-field-values">
          <span v-for="(value, name) in detail.field_values || {}" :key="String(name)" class="ra-chip">
            {{ name }} = <b>{{ formatValue(value) }}</b>
          </span>
        </div>

        <div class="ra-compare-grid" data-testid="compare-panel">
          <article class="ra-compare-card ra-historical">
            <h4>历史重演（封存依据 {{ detail['版本'] || 'A' }}）</h4>
            <button class="btn" type="button" data-testid="replay-button" :disabled="replaying" @click="doReplay">
              {{ replaying ? '历史重演中…' : '历史重演' }}
            </button>
            <strong class="ra-big-value" data-testid="replay-value">
              {{ replayResult ? formatValue(replayResult.replayed_value) : '—' }}
            </strong>
            <p v-if="replayResult" class="ra-muted">
              与封存值一致：
              <b :data-ok="replayResult.consistent">{{ replayResult.consistent ? '是 ✓' : '否' }}</b>
            </p>
          </article>

          <article class="ra-compare-card ra-current">
            <h4>当前解释（现行生效规则）</h4>
            <button class="btn" type="button" data-testid="current-interpret-button" @click="doCurrent">
              当前解释（按现行规则）
            </button>
            <strong class="ra-big-value" data-testid="current-value">
              {{ currentResult ? formatValue(currentResult.parsed_value) : '—' }}
            </strong>
            <p v-if="currentResult" class="ra-muted">
              现行版本：{{ currentResult['版本'] || currentResult.rule_version || '未知' }}
            </p>
          </article>
        </div>

        <p
          v-if="compareResult && compareResult.bases_distinct"
          class="ra-distinct"
          data-testid="bases-distinct"
        >
          两份依据分明：历史重演 = <b>{{ formatValue(compareResult.historical_value) }}</b>，
          当前解释 = <b>{{ formatValue(compareResult.current_value) }}</b>。
        </p>

        <!-- 留证中：续办确认 -->
        <div v-if="detail.status === '留证中'" class="ra-confirm-box" data-testid="draft-confirm-box">
          <p>该档案仍在留证中，完成确认后将永久可重演；重试使用同一确认令牌，不会产生第二份。</p>
          <button
            class="btn primary"
            type="button"
            data-testid="confirm-archive-button"
            :disabled="confirming"
            @click="confirmDetail(false)"
          >
            {{ confirming ? '确认中…' : '确认完成封存' }}
          </button>
          <button
            class="btn"
            type="button"
            data-testid="snapshot-confirm-button"
            :disabled="confirming"
            @click="confirmDetail(true)"
          >
            按冻结快照确认（不采用新偏移）
          </button>
          <button
            v-if="confirmNetworkFailed"
            class="btn primary"
            type="button"
            data-testid="retry-confirm-button"
            @click="confirmDetail(lastResolveSnapshot)"
          >
            重试确认同一档案号
          </button>
          <p v-if="confirmError" class="error-text" data-testid="confirm-error">{{ confirmError }}</p>
          <div v-if="confirmConflict" class="ra-conflict" data-testid="confirm-conflict">
            <p>{{ confirmConflict.message }}</p>
            <button class="btn primary" type="button" data-testid="confirm-resolve-snapshot" @click="confirmDetail(true)">
              按封存依据完成
            </button>
          </div>
        </div>

        <p v-if="detail.status === '已封存'" class="ra-ok-text" data-testid="sealed-badge">
          ✓ 已封存（已归档），档案号 <b>{{ detail.archive_no }}</b> 永久可重演。
        </p>

        <div class="page-actions ra-modal-actions">
          <button class="btn" type="button" data-testid="close-detail" @click="closeDetail">关闭</button>
        </div>
      </div>
    </div>
  </section>
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue'

import {
  archiveApi,
  clearWorkbenchDraft,
  frameToken,
  loadWorkbenchDraft,
  saveWorkbenchDraft,
} from '@/api/reviewArchive'
import type { AnyResult, HttpResult } from '@/api/reviewArchive'

const protocol = ref('温度协议')
const rawHex = ref('A55A0C1C')
const operator = ref('')
const protocolOptions = ref<string[]>(['温度协议', 'TEMP'])

const parsing = ref(false)
const parseResult = ref<AnyResult | null>(null)
const parseError = ref('')

const sealing = ref(false)
const sealMessage = ref('')
const sealError = ref('')
const networkFailed = ref(false)
const pendingMode = ref<'seal' | 'draft'>('seal')
const lastArchiveNo = ref('')
const conflict = ref<AnyResult | null>(null)

const drafts = ref<AnyResult[]>([])
const archives = ref<AnyResult[]>([])

const detail = ref<AnyResult | null>(null)
const replayResult = ref<AnyResult | null>(null)
const currentResult = ref<AnyResult | null>(null)
const compareResult = ref<AnyResult | null>(null)
const replaying = ref(false)
const confirming = ref(false)
const confirmError = ref('')
const confirmNetworkFailed = ref(false)
const confirmConflict = ref<AnyResult | null>(null)
const lastResolveSnapshot = ref(true)

function formatValue(value: unknown): string {
  if (value === null || value === undefined || value === '') return '—'
  if (typeof value === 'number') return Number.isInteger(value) ? String(value) : value.toFixed(2)
  return String(value)
}

// 同一完成态在不同命名习惯下也称“已归档”，文案同时保留两个关键词。
function statusText(status: unknown): string {
  return status === '已封存' ? '已封存 · 已归档' : String(status ?? '—')
}

function normalizedHex(): string {
  return rawHex.value.replace(/0x/gi, '').replace(/[\s:,_-]/g, '').toUpperCase()
}

function frameKey(): string {
  return `${normalizedHex()}|${protocol.value.trim()}`
}

function persistWorkbench(extra: AnyResult = {}): void {
  saveWorkbenchDraft({
    protocol: protocol.value,
    rawHex: rawHex.value,
    operator: operator.value,
    parseResult: parseResult.value,
    lastArchiveNo: lastArchiveNo.value,
    ...extra,
  })
}

async function loadDemo(): Promise<void> {
  parseError.value = ''
  const demo = await archiveApi.demo()
  if (!demo.body.ok && demo.networkError) {
    parseError.value = '无法连接后端载入示例'
    return
  }
  protocol.value = demo.body.protocol_type || '温度协议'
  rawHex.value = demo.body.raw_hex || 'A55A0C1C'
  protocolOptions.value = ['温度协议', 'TEMP', ...(demo.body.protocol_aliases || [])]
  await switchDemo('A', true)
}

async function switchDemo(version: 'A' | 'B', parseAfter = true): Promise<void> {
  await archiveApi.applyDemoVersion(version)
  if (parseAfter) await runParse()
}

async function runParse(): Promise<void> {
  parseError.value = ''
  parseResult.value = null
  conflict.value = null
  if (!normalizedHex()) {
    parseError.value = '请先填写历史报文原帧（HEX）'
    return
  }
  parsing.value = true
  const result = await archiveApi.parse({
    raw_hex: rawHex.value,
    protocol_type: protocol.value,
  })
  parsing.value = false
  if (result.networkError || result.status === 0) {
    parseError.value = '网络异常，解析请求未完成，请重试'
    return
  }
  if (!result.body.ok) {
    parseError.value = result.body.message || '解析失败'
    return
  }
  parseResult.value = result.body
  persistWorkbench()
}

function sealPayload(): AnyResult {
  return {
    raw_hex: rawHex.value,
    protocol_type: protocol.value,
    operator: operator.value || undefined,
    // 直接带回页面上这一次成功解析的完整结果（含冻结规则快照），
    // 保证原帧、字段值、版本严格对应同一次解析。
    parse_result: parseResult.value,
  }
}

function handleSealResult(result: HttpResult, mode: 'seal' | 'draft'): void {
  sealing.value = false
  if (result.networkError) {
    networkFailed.value = true
    pendingMode.value = mode
    sealError.value = '只收到中断的回复，档案可能已经建立；请点击重试，不会产生第二份。'
    persistWorkbench({ pendingMode: mode })
    return
  }
  networkFailed.value = false
  const body = result.body
  if (result.status === 409 || body.conflict) {
    conflict.value = body
    lastArchiveNo.value = body.archive_no || lastArchiveNo.value
    sealError.value = body.message || '规则版本冲突'
    if (body.archive_no) persistWorkbench({ lastArchiveNo: body.archive_no })
    return
  }
  if (!body.ok) {
    sealError.value = body.message || '封存失败'
    return
  }
  lastArchiveNo.value = body.archive_no
  sealMessage.value =
    mode === 'draft' ? '留证草稿已保存，可在下方“未完成留证”继续办理' : '档案已封存，可随时历史重演'
  sealError.value = ''
  conflict.value = null
  persistWorkbench({ lastArchiveNo: body.archive_no })
  void loadDrafts()
  void loadArchives()
  if (mode === 'seal') {
    clearWorkbenchDraft()
    saveWorkbenchDraft({ protocol: protocol.value, rawHex: rawHex.value, lastArchiveNo: body.archive_no })
  }
}

async function sealArchive(): Promise<void> {
  if (!parseResult.value) {
    sealError.value = '请先成功解析一次报文，再封存解析依据'
    return
  }
  sealing.value = true
  sealError.value = ''
  sealMessage.value = ''
  networkFailed.value = false
  const key = frameToken(frameKey())
  persistWorkbench({ idemKey: key })
  const result = await archiveApi.seal(sealPayload(), key)
  handleSealResult(result, 'seal')
}

async function saveDraft(): Promise<void> {
  if (!parseResult.value) {
    sealError.value = '请先成功解析一次报文，再存留证'
    return
  }
  sealing.value = true
  sealError.value = ''
  const key = frameToken(`${frameKey()}:draft`)
  const result = await archiveApi.createDraft(
    { ...sealPayload(), draft_id: key },
    key,
  )
  handleSealResult(result, 'draft')
}

async function retryLast(): Promise<void> {
  // 令牌由 frameKey 稳定派生，重试必然与首次相同。
  if (pendingMode.value === 'draft') await saveDraft()
  else await sealArchive()
}

async function resolveWithSnapshot(): Promise<void> {
  if (!conflict.value?.archive_no) return
  const no = String(conflict.value.archive_no)
  const lockVersion = conflict.value.archive?.lock_version
  const result = await archiveApi.confirm(
    no,
    { use_snapshot: true, lock_version: lockVersion, force: true },
    frameToken(`${frameKey()}:confirm:${no}`),
  )
  if (result.body.ok) {
    conflict.value = null
    sealMessage.value = '已按封存的原始依据完成，历史重演保持原值'
    void loadArchives()
    await openDetail(no)
  } else {
    sealError.value = result.body.message || '完成封存失败'
  }
}

async function loadDrafts(): Promise<void> {
  const result = await archiveApi.drafts()
  if (result.body.ok !== false) drafts.value = result.body.items || []
}

async function loadArchives(): Promise<void> {
  const result = await archiveApi.list()
  archives.value = result.body.items || []
}

async function continueDraft(no: string): Promise<void> {
  await openDetail(no)
  const res = await archiveApi.detail(no)
  // 详情接口返回富视图，真正的档案记录在 archive/entry 字段内。
  const record: AnyResult = res.body.archive || res.body.entry || res.body
  rawHex.value = record['原帧'] || record.raw_hex || ''
  protocol.value = record['协议类型'] || record.protocol_type || protocol.value
  parseResult.value = record.parse_snapshot || null
  lastArchiveNo.value = no
  persistWorkbench({ lastArchiveNo: no })
}

async function openDetail(no: string): Promise<void> {
  const res = await archiveApi.detail(no)
  if (!res.body.ok && res.status === 404) return
  detail.value = res.body.archive || res.body
  replayResult.value = null
  currentResult.value = null
  compareResult.value = null
  confirmError.value = ''
  confirmConflict.value = null
  confirmNetworkFailed.value = false
  // 打开档案即自动重演一次，直接兑现“重开档案仍得 12”。
  await doReplay()
  const compare = await archiveApi.compare(no)
  if (compare.body?.ok !== false) compareResult.value = compare.body
  const current = await archiveApi.current(no)
  if (current.body?.ok !== false) currentResult.value = current.body
}

function closeDetail(): void {
  detail.value = null
}

async function doReplay(): Promise<void> {
  if (!detail.value) return
  replaying.value = true
  const no = String(detail.value.archive_no)
  const result = await archiveApi.replay(no)
  replaying.value = false
  if (result.body.ok !== false) replayResult.value = result.body
}

async function doCurrent(): Promise<void> {
  if (!detail.value) return
  const no = String(detail.value.archive_no)
  const result = await archiveApi.current(no)
  if (result.body.ok !== false) currentResult.value = result.body
}

async function confirmDetail(useSnapshot: boolean): Promise<void> {
  if (!detail.value) return
  const no = String(detail.value.archive_no)
  confirming.value = true
  confirmError.value = ''
  confirmNetworkFailed.value = false
  confirmConflict.value = null
  lastResolveSnapshot.value = useSnapshot
  const key = frameToken(`${frameKey()}:confirm:${no}`)
  const result: HttpResult = await archiveApi.confirm(
    no,
    useSnapshot ? { use_snapshot: true, force: true } : {},
    key,
  )
  confirming.value = false
  if (result.networkError) {
    confirmNetworkFailed.value = true
    confirmError.value = '回复中断，确认可能已生效；请重试，档案号不变。'
    return
  }
  if (result.status === 409 || result.body.conflict) {
    confirmConflict.value = result.body
    return
  }
  if (!result.body.ok) {
    confirmError.value = result.body.message || '确认失败'
    return
  }
  confirmNetworkFailed.value = false
  detail.value = result.body.archive || result.body
  await loadDrafts()
  await loadArchives()
  await openDetail(no)
}

onMounted(async () => {
  // 回到原界面：优先还原断网/刷新前的办理现场。
  const saved = loadWorkbenchDraft()
  if (saved) {
    protocol.value = saved.protocol || protocol.value
    rawHex.value = saved.rawHex || rawHex.value
    operator.value = saved.operator || ''
    parseResult.value = saved.parseResult || null
    lastArchiveNo.value = saved.lastArchiveNo || ''
  }
  await Promise.all([loadDrafts(), loadArchives()])
  try {
    const rules = await fetch('/api/msg_decode?size=200').then((r) => r.json())
    const names = new Set<string>(protocolOptions.value)
    for (const row of rules.items || []) {
      if (row['协议类型']) names.add(String(row['协议类型']))
    }
    protocolOptions.value = [...names]
  } catch {
    /* 协议候选仅为便利功能 */
  }
})
</script>

<style scoped>
.ra-panel {
  background: #fff;
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 14px 16px;
  margin: 12px 0 16px;
}
.ra-head {
  display: flex;
  justify-content: space-between;
  gap: 16px;
  align-items: flex-start;
  flex-wrap: wrap;
}
.ra-head h3 {
  margin: 0 0 6px;
  font-size: 16px;
}
.ra-tip {
  color: var(--muted);
  font-size: 12.5px;
  margin: 0;
  max-width: 720px;
  line-height: 1.6;
}
.ra-demo {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}
.ra-parse-form {
  display: flex;
  gap: 12px;
  align-items: flex-end;
  margin-top: 12px;
  flex-wrap: wrap;
}
.ra-field {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 12px;
  color: var(--muted);
}
.ra-field input,
.ra-field textarea {
  border: 1px solid var(--border);
  border-radius: 6px;
  padding: 7px 9px;
  font-size: 13px;
  color: #1f2937;
  min-width: 200px;
  font-family: inherit;
}
.ra-field-grow {
  flex: 1;
  min-width: 260px;
}
.ra-parse-actions {
  padding-bottom: 2px;
}
.ra-parse-result {
  margin-top: 12px;
  border-top: 1px dashed var(--border);
  padding-top: 12px;
}
.ra-value-card {
  display: flex;
  align-items: baseline;
  gap: 12px;
}
.ra-value-card strong {
  font-size: 26px;
  color: var(--brand);
}
.ra-muted {
  color: var(--muted);
  font-size: 12.5px;
}
.ra-fields,
.ra-detail-fields {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
  margin: 8px 0;
}
.ra-chip {
  background: #f1f5f9;
  border-radius: 999px;
  padding: 3px 10px;
  font-size: 12.5px;
}
.ra-details {
  margin: 6px 0 10px;
  font-size: 12px;
}
.ra-details pre {
  background: #0f172a;
  color: #e2e8f0;
  padding: 10px;
  border-radius: 8px;
  overflow: auto;
  max-height: 220px;
}
.ra-seal-row {
  display: flex;
  gap: 10px;
  align-items: center;
  flex-wrap: wrap;
}
.ra-operator {
  border: 1px solid var(--border);
  border-radius: 6px;
  padding: 7px 9px;
  min-width: 180px;
}
.ra-retry {
  animation: ra-pulse 1.4s infinite;
}
@keyframes ra-pulse {
  0%, 100% { box-shadow: 0 0 0 0 rgb(31 111 235 / 35%); }
  50% { box-shadow: 0 0 0 5px rgb(31 111 235 / 0%); }
}
.ra-ok-text {
  color: #15803d;
  font-size: 13px;
  margin: 8px 0 0;
}
.ra-archive-no-line {
  margin-top: 8px;
  font-size: 14px;
  display: flex;
  gap: 10px;
  align-items: center;
}
.ra-conflict {
  margin-top: 10px;
  border: 1px solid #f0a020;
  background: #fff7e8;
  border-radius: 8px;
  padding: 10px 12px;
  font-size: 13px;
}
.ra-compare-line {
  line-height: 1.7;
}
.ra-columns {
  display: grid;
  grid-template-columns: minmax(260px, 1fr) minmax(320px, 1.4fr);
  gap: 12px;
  margin-top: 14px;
}
@media (max-width: 980px) {
  .ra-columns {
    grid-template-columns: 1fr;
  }
}
.ra-card {
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 10px 12px;
  background: #fcfdff;
}
.ra-card-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
}
.ra-card-head h4 {
  margin: 0 0 8px;
  font-size: 14px;
}
.ra-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
  max-height: 260px;
  overflow: auto;
}
.ra-list li {
  display: flex;
  gap: 8px;
  align-items: center;
  font-size: 12.5px;
  border-bottom: 1px dashed #eef2f7;
  padding-bottom: 6px;
}
.ra-no {
  font-weight: 700;
  color: #0f3d91;
  white-space: nowrap;
}
.ra-ellipsis {
  flex: 1;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.ra-tag {
  font-size: 11px;
  border-radius: 4px;
  padding: 1px 6px;
  background: #fef3c7;
  color: #92400e;
  white-space: nowrap;
}
.ra-tag[data-sealed='true'] {
  background: #dcfce7;
  color: #166534;
}
.ra-detail-modal {
  width: min(760px, 100%);
}
.ra-compare-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 12px;
  margin: 12px 0;
}
@media (max-width: 640px) {
  .ra-compare-grid {
    grid-template-columns: 1fr;
  }
}
.ra-compare-card {
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 12px;
  display: flex;
  flex-direction: column;
  gap: 8px;
  align-items: flex-start;
}
.ra-historical {
  background: #f0f7ff;
  border-color: #b9d6ff;
}
.ra-current {
  background: #f8fafc;
}
.ra-compare-card h4 {
  margin: 0;
  font-size: 13.5px;
}
.ra-big-value {
  font-size: 32px;
  line-height: 1.1;
}
.ra-distinct {
  background: #ecfdf3;
  border: 1px solid #86efac;
  color: #166534;
  border-radius: 8px;
  padding: 8px 10px;
  font-size: 13.5px;
}
.ra-confirm-box {
  border-top: 1px dashed var(--border);
  padding-top: 10px;
  display: flex;
  gap: 10px;
  align-items: center;
  flex-wrap: wrap;
  font-size: 13px;
}
.ra-modal-actions {
  justify-content: flex-end;
  margin-top: 14px;
}
code {
  background: #f1f5f9;
  padding: 1px 6px;
  border-radius: 4px;
}
</style>
