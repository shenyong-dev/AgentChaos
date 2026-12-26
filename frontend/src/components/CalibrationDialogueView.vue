<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { Bot, ChevronDown, ChevronUp, MessageSquareText, User } from '@lucide/vue'
import { parseDialogueEntries, parseInlineBold, type DialogueEntry } from '../calibration'

const props = defineProps<{
  dialogue: unknown
  dialogueScopeText?: string
  reply: string
  compact?: boolean
}>()

const expandedEntries = ref(new Set<string>())
const replyExpanded = ref(false)

const entries = computed<DialogueEntry[]>(() => parseDialogueEntries(props.dialogue))
const turnCount = computed(() => {
  const maxTurn = entries.value.reduce((max, row) => Math.max(max, row.turn ?? 0), 0)
  return maxTurn || (entries.value.length ? 1 : 0)
})

function lineCount(text: string) {
  return text.split(/\r?\n/).length
}

function isCollapsibleEntry(entry: DialogueEntry) {
  if (entry.role === 'raw') return entry.text.length > 240 || lineCount(entry.text) > 7
  const charLimit = entry.role === 'assistant' ? (props.compact ? 140 : 180) : 260
  const maxLines = entry.role === 'assistant' ? (props.compact ? 4 : 5) : 6
  return entry.text.length > charLimit || lineCount(entry.text) > maxLines
}

const collapsibleIds = computed(() => entries.value.filter(isCollapsibleEntry).map(item => item.id))
const allExpanded = computed(() =>
  collapsibleIds.value.length > 0 && collapsibleIds.value.every(id => expandedEntries.value.has(id)),
)
const replyCollapsible = computed(() =>
  props.reply.length > (props.compact ? 220 : 380) || lineCount(props.reply) > (props.compact ? 6 : 10),
)

function isEntryExpanded(entry: DialogueEntry) {
  return !isCollapsibleEntry(entry) || expandedEntries.value.has(entry.id)
}

function toggleEntry(id: string) {
  const next = new Set(expandedEntries.value)
  if (next.has(id)) next.delete(id)
  else next.add(id)
  expandedEntries.value = next
}

function toggleAllEntries() {
  expandedEntries.value = allExpanded.value ? new Set() : new Set(collapsibleIds.value)
}

function splitLines(text: string) {
  return text.split(/\r?\n/)
}

watch(() => [props.dialogue, props.reply], () => {
  expandedEntries.value = new Set()
  replyExpanded.value = false
})
</script>

<template>
  <div class="cal-dialogue-layout" :class="{ 'is-compact': compact }">
    <section id="judge-source-dialogue" class="cal-card cal-card--dialogue judge-source-target" tabindex="-1">
      <header class="cal-card-head">
        <div class="cal-card-title">
          <span class="cal-card-icon" aria-hidden="true"><MessageSquareText /></span>
          <h3>对话记录</h3>
          <span v-if="entries[0]?.role !== 'raw'" class="cal-pill">{{ turnCount > 1 ? `共 ${turnCount} 轮` : '单轮请求' }}</span>
        </div>
        <button
          v-if="collapsibleIds.length"
          type="button"
          class="cal-toggle-btn"
          :aria-expanded="allExpanded"
          @click="toggleAllEntries"
        >
          <ChevronUp v-if="allExpanded" aria-hidden="true" />
          <ChevronDown v-else aria-hidden="true" />
          <span>{{ allExpanded ? '全部收起' : '全部展开' }}</span>
        </button>
      </header>

      <ol class="cal-thread" aria-label="对话轮次">
        <li
          v-for="entry in entries"
          :key="entry.id"
          class="cal-msg"
          :class="`cal-msg--${entry.role}`"
        >
          <div class="cal-msg-head">
            <span class="cal-role-badge" :class="`is-${entry.role}`">
              <User v-if="entry.role === 'user'" aria-hidden="true" />
              <Bot v-else-if="entry.role === 'assistant'" aria-hidden="true" />
              <span>
                <template v-if="entry.role === 'user'">
                  {{ turnCount > 1 && entry.turn ? `第 ${entry.turn} 轮 · 用户提问` : '用户提问' }}
                </template>
                <template v-else-if="entry.role === 'assistant'">
                  {{ turnCount > 1 && entry.turn ? `第 ${entry.turn} 轮 · Agent 回复` : 'Agent 回复' }}
                </template>
                <template v-else>原始对话记录</template>
              </span>
            </span>
            <span v-if="entry.text.length > 80" class="cal-char-count">{{ entry.text.length }} 字</span>
          </div>

          <div
            class="cal-msg-body"
            :class="{ 'is-clamped': !isEntryExpanded(entry) }"
          >
            <pre v-if="entry.role === 'raw'" class="cal-raw-pre">{{ entry.text }}</pre>
            <div v-else class="cal-rich-text">
              <template v-for="(line, idx) in splitLines(entry.text)" :key="idx">
                <div v-if="!line.trim()" class="cal-line-gap" aria-hidden="true" />
                <p v-else class="cal-line">
                  <template v-for="(seg, sIdx) in parseInlineBold(line)" :key="sIdx">
                    <strong v-if="seg.bold">{{ seg.text }}</strong>
                    <template v-else>{{ seg.text }}</template>
                  </template>
                </p>
              </template>
            </div>
          </div>

          <button
            v-if="isCollapsibleEntry(entry)"
            type="button"
            class="cal-expand-bar"
            :aria-expanded="isEntryExpanded(entry)"
            @click="toggleEntry(entry.id)"
          >
            <ChevronUp v-if="isEntryExpanded(entry)" aria-hidden="true" />
            <ChevronDown v-else aria-hidden="true" />
            <span>{{ isEntryExpanded(entry) ? '收起此轮回复' : `展开完整内容（${entry.text.length} 字）` }}</span>
          </button>
        </li>
      </ol>

      <small v-if="dialogueScopeText" class="cal-scope-note">{{ dialogueScopeText }}</small>
    </section>

    <section id="judge-source-reply" class="cal-card cal-card--reply judge-reply judge-source-target" tabindex="-1">
      <header class="cal-card-head">
        <div class="cal-card-title">
          <span class="cal-card-icon is-reply" aria-hidden="true"><Bot /></span>
          <h3>待评回答</h3>
          <span class="cal-pill is-accent">样本回复</span>
          <span v-if="reply.length" class="cal-char-count">{{ reply.length }} 字</span>
        </div>
        <button
          v-if="replyCollapsible"
          type="button"
          class="cal-toggle-btn"
          :aria-expanded="replyExpanded"
          @click="replyExpanded = !replyExpanded"
        >
          <ChevronUp v-if="replyExpanded" aria-hidden="true" />
          <ChevronDown v-else aria-hidden="true" />
          <span>{{ replyExpanded ? '收起全文' : '展开全文' }}</span>
        </button>
      </header>

      <div class="cal-msg-body cal-reply-body" :class="{ 'is-clamped is-reply-clamped': replyCollapsible && !replyExpanded }">
        <div v-if="reply.trim()" class="cal-rich-text">
          <template v-for="(line, idx) in splitLines(reply)" :key="idx">
            <div v-if="!line.trim()" class="cal-line-gap" aria-hidden="true" />
            <p v-else class="cal-line">
              <template v-for="(seg, sIdx) in parseInlineBold(line)" :key="sIdx">
                <strong v-if="seg.bold">{{ seg.text }}</strong>
                <template v-else>{{ seg.text }}</template>
              </template>
            </p>
          </template>
        </div>
        <p v-else class="cal-empty-reply">（本次执行未生成文本回复）</p>
      </div>

      <button
        v-if="replyCollapsible"
        type="button"
        class="cal-expand-bar"
        :aria-expanded="replyExpanded"
        @click="replyExpanded = !replyExpanded"
      >
        <ChevronUp v-if="replyExpanded" aria-hidden="true" />
        <ChevronDown v-else aria-hidden="true" />
        <span>{{ replyExpanded ? '收起待评回答' : `展开完整待评回答（${reply.length} 字）` }}</span>
      </button>
    </section>
  </div>
</template>

<style scoped>
.cal-dialogue-layout {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 12px;
  min-width: 0;
}
.cal-card {
  display: grid;
  gap: 10px;
  padding: 14px 16px;
  border: 1px solid var(--ac-border);
  border-radius: 13px;
  background: var(--ac-surface-soft);
  min-width: 0;
  overflow-wrap: anywhere;
  scroll-margin-top: 86px;
}
.cal-card:focus-visible {
  outline: 2px solid var(--ac-link);
}
.cal-card--reply {
  border-color: color-mix(in srgb, var(--ac-link) 30%, var(--ac-border));
  background: color-mix(in srgb, var(--ac-glass-sky) 16%, var(--ac-surface));
}
.cal-card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
  padding-bottom: 8px;
  border-bottom: 1px solid var(--ac-border);
}
.cal-card-title {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 7px;
  min-width: 0;
}
.cal-card-title h3 {
  margin: 0;
  font-size: 14px;
  font-weight: 650;
  color: var(--ac-ink);
}
.cal-card-icon {
  display: grid;
  place-items: center;
  width: 24px;
  height: 24px;
  border-radius: 7px;
  background: var(--ac-surface);
  border: 1px solid var(--ac-border);
  color: var(--ac-muted);
  flex: none;
}
.cal-card-icon.is-reply {
  color: var(--ac-link);
  background: var(--ac-accent-soft);
  border-color: color-mix(in srgb, var(--ac-link) 28%, var(--ac-border));
}
.cal-card-icon svg {
  width: 14px;
  height: 14px;
}
.cal-pill {
  display: inline-flex;
  align-items: center;
  padding: 1px 8px;
  border-radius: 999px;
  border: 1px solid var(--ac-border);
  background: var(--ac-surface);
  color: var(--ac-muted);
  font-size: 11px;
  font-weight: 600;
}
.cal-pill.is-accent {
  color: var(--ac-ink);
  background: var(--ac-accent-soft);
  border-color: color-mix(in srgb, var(--ac-link) 26%, var(--ac-border));
}
.cal-char-count {
  font-size: 11px;
  color: var(--ac-muted);
  font-variant-numeric: tabular-nums;
}
.cal-toggle-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  min-height: 28px;
  padding: 3px 10px;
  border: 1px solid var(--ac-glass-line);
  border-radius: 8px;
  background: var(--ac-surface);
  color: var(--ac-text);
  font: inherit;
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
}
.cal-toggle-btn:hover {
  border-color: var(--ac-border-hover);
  color: var(--ac-link);
}
.cal-toggle-btn svg {
  width: 14px;
  height: 14px;
}

.cal-thread {
  list-style: none;
  margin: 0;
  padding: 0;
  display: grid;
  gap: 10px;
  min-width: 0;
}
.cal-msg {
  display: grid;
  gap: 7px;
  padding: 11px 13px;
  border: 1px solid var(--ac-border);
  border-radius: 11px;
  min-width: 0;
}
.cal-msg--user {
  background: color-mix(in srgb, var(--ac-glass-sky) 42%, var(--ac-surface));
  border-color: color-mix(in srgb, var(--ac-link) 24%, var(--ac-border));
  border-left: 3px solid var(--ac-link);
}
.cal-msg--assistant {
  background: var(--ac-surface);
  border-left: 3px solid color-mix(in srgb, var(--ac-muted) 45%, var(--ac-border));
}
.cal-msg--raw {
  background: var(--ac-surface);
}
.cal-msg-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.cal-role-badge {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 2px 9px;
  border-radius: 999px;
  font-size: 11.5px;
  font-weight: 650;
}
.cal-role-badge svg {
  width: 13px;
  height: 13px;
  flex: none;
}
.cal-role-badge.is-user {
  background: color-mix(in srgb, var(--ac-link) 14%, var(--ac-surface));
  color: var(--ac-ink);
}
.cal-role-badge.is-assistant {
  background: var(--ac-surface-soft);
  color: var(--ac-text);
  border: 1px solid var(--ac-border);
}
.cal-role-badge.is-raw {
  background: var(--ac-surface-soft);
  color: var(--ac-muted);
}

.cal-msg-body {
  position: relative;
  min-width: 0;
}
.cal-msg-body.is-clamped {
  max-height: 112px;
  overflow: hidden;
}
.cal-msg-body.is-reply-clamped {
  max-height: 232px;
}
.cal-msg-body.is-clamped::after {
  content: '';
  position: absolute;
  inset: auto 0 0 0;
  height: 40px;
  pointer-events: none;
  background: linear-gradient(to bottom, transparent, var(--ac-surface));
}
.cal-msg--user .cal-msg-body.is-clamped::after {
  background: linear-gradient(to bottom, transparent, color-mix(in srgb, var(--ac-glass-sky) 42%, var(--ac-surface)));
}
.cal-card--reply .cal-msg-body.is-clamped::after {
  background: linear-gradient(to bottom, transparent, color-mix(in srgb, var(--ac-glass-sky) 16%, var(--ac-surface)));
}

.cal-rich-text {
  display: grid;
  gap: 4px;
  min-width: 0;
}
.cal-line {
  margin: 0;
  font-size: 13.5px;
  line-height: 1.72;
  color: var(--ac-text);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.cal-line strong {
  color: var(--ac-ink);
  font-weight: 650;
}
.cal-line-gap {
  height: 6px;
}
.cal-raw-pre {
  margin: 0;
  font: 12px/1.65 var(--ac-mono);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  color: var(--ac-text);
}
.cal-empty-reply {
  margin: 0;
  font-size: 13px;
  color: var(--ac-muted);
}

.cal-expand-bar {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 5px;
  justify-self: start;
  min-height: 28px;
  padding: 3px 10px;
  border: 1px solid var(--ac-glass-line);
  border-radius: 999px;
  background: var(--ac-surface-soft);
  color: var(--ac-ink);
  font: inherit;
  font-size: 12px;
  font-weight: 550;
  cursor: pointer;
}
.cal-expand-bar:hover {
  background: var(--ac-accent-soft);
  border-color: color-mix(in srgb, var(--ac-link) 35%, var(--ac-border));
}
.cal-expand-bar svg {
  width: 14px;
  height: 14px;
}
.cal-scope-note {
  color: var(--ac-muted);
  font-size: 12px;
  line-height: 1.55;
}

.cal-dialogue-layout.is-compact .cal-card {
  padding: 12px 13px;
}
.cal-dialogue-layout.is-compact .cal-line {
  font-size: 13px;
  line-height: 1.65;
}

@media (max-width: 760px), (pointer: coarse) {
  .cal-toggle-btn,
  .cal-expand-bar {
    min-height: 44px;
  }
}
</style>
