<script setup lang="ts">
import InfoHint from './InfoHint.vue'
import OfflineDemoLink from './OfflineDemoLink.vue'
import SignInArtwork from './SignInArtwork.vue'
import ThemeToggle from './ThemeToggle.vue'
import { computed, nextTick, ref } from 'vue'
import { roleLabel } from '../roles'
import { ElButton, ElInput } from 'element-plus'
import 'element-plus/es/components/button/style/css'
import 'element-plus/es/components/input/style/css'
import { ArrowRight, Eye, EyeOff, LockKeyhole, LogOut, TriangleAlert, UserRound } from '@lucide/vue'
import { session, loginSession, logoutSession, restoreSession } from '../api/session'

const brandIcon = `${import.meta.env.BASE_URL}favicon.svg?v=ac2`
const teamCloud = import.meta.env.VITE_DEPLOYMENT_MODE === 'team'
const username = ref(''), password = ref(''), busy = ref(false), error = ref(''), revealed = ref(false)
const passwordField = ref<InstanceType<typeof ElInput>>()
const signedOut = computed(() => session.message.value === '已退出登录。')
const loginError = computed(() => busy.value ? '' : error.value || (signedOut.value ? '' : session.message.value))
async function login() {
  if (busy.value || !username.value.trim() || !password.value) return
  busy.value = true; error.value = ''; revealed.value = false
  try { await loginSession(username.value.trim(), password.value) }
  catch (value) {
    if ((value as Error).name === 'AbortError') return
    error.value = (value as Error).message
  }
  finally {
    password.value = ''; revealed.value = false; busy.value = false
    if (error.value) void nextTick(() => passwordField.value?.focus())
  }
}
async function logout() {
  if (busy.value) return
  busy.value = true; error.value = ''
  try { await logoutSession() }
  catch (value) { error.value = `退出未确认。${(value as Error).message}。请重试以关闭服务端会话。` }
  finally { busy.value = false }
}
</script>
<template>
  <div v-if="session.identity.value" class="session-identity" role="group" :aria-label="`当前账号 ${session.identity.value.username}，${roleLabel(session.identity.value.role)}`">
    <span class="session-avatar" aria-hidden="true">{{ session.identity.value.username.slice(0, 1).toUpperCase() }}</span>
    <div class="session-username" :title="session.identity.value.username">
      <strong>{{ session.identity.value.username }}</strong>
      <small>{{ roleLabel(session.identity.value.role) }}</small>
    </div>
    <ElButton class="session-exit" text :loading="busy" aria-label="退出 / 切换账号" title="退出 / 切换账号" @click="logout"><LogOut v-if="!busy" aria-hidden="true" /></ElButton>
    <p v-if="error" role="alert" class="session-error">{{ error }}</p>
  </div>
  <section v-else class="session-login" aria-label="平台统一登录">
    <header class="sign-in-header">
      <div class="sign-in-brand-label">
        <img :src="brandIcon" width="36" height="36" alt="" />
        <span>智能体可靠性测试</span>
      </div>
      <div class="sign-in-tools"><ThemeToggle /></div>
    </header>
    <SignInArtwork :pending="busy" />
    <div class="sign-in-content">
      <div class="sign-in-body">
        <h1>登录 AgentChaos</h1>
        <p v-if="!session.ready.value" class="sign-in-restoring" role="status">正在恢复登录会话…</p>
        <form v-else class="sign-in-fields" :aria-busy="busy" @submit.prevent="login">
          <div class="sign-in-field">
            <label for="platform-username">账号</label>
            <ElInput id="platform-username" v-model="username" aria-label="平台账号" autocomplete="username" autocapitalize="none" :spellcheck="false" :disabled="busy" :prefix-icon="UserRound" />
          </div>
          <div class="sign-in-field">
            <label for="platform-password">密码</label>
            <ElInput id="platform-password" ref="passwordField" v-model="password" aria-label="平台密码" :type="revealed ? 'text' : 'password'" autocomplete="current-password" :disabled="busy" :prefix-icon="LockKeyhole" :aria-describedby="loginError ? 'sign-in-error' : undefined">
              <template #suffix>
                <button type="button" class="sign-in-reveal" aria-label="显示密码" :aria-pressed="revealed" :title="revealed ? '隐藏密码' : '显示密码'" :disabled="busy" @mousedown.prevent @click="revealed = !revealed">
                  <component :is="revealed ? EyeOff : Eye" aria-hidden="true" />
                </button>
              </template>
            </ElInput>
          </div>
          <ElButton class="sign-in-submit" native-type="submit" type="primary"
            :data-pending="busy || undefined" :disabled="busy || !username.trim() || !password">
            <span>{{ busy ? '正在验证…' : '登录平台' }}</span>
            <span v-if="busy" class="sign-in-pending-dot" aria-hidden="true"></span>
            <ArrowRight v-else aria-hidden="true" />
          </ElButton>
        </form>
        <div v-if="session.ready.value" class="sign-in-feedback">
          <p v-if="loginError" id="sign-in-error" class="session-error" role="alert"><TriangleAlert aria-hidden="true" /><span>{{ loginError }}</span></p>
          <p v-else-if="signedOut && !busy" class="sign-in-notice" role="status">{{ session.message.value }}</p>
        </div>
        <p class="sign-in-announcement" role="status">{{ busy ? '正在验证账号' : '' }}</p>
      </div>
      <footer class="sign-in-footer">
        <OfflineDemoLink v-if="!teamCloud" />
        <div class="sign-in-session"><InfoHint label="登录会话" text="登录时间与账号权限由服务端核对。退出后会关闭服务端会话。" /><span aria-hidden="true">登录会话</span></div>
        <ElButton v-if="session.ready.value && session.message.value && !signedOut && !error" class="sign-in-retry" text @click="restoreSession">重试恢复会话</ElButton>
      </footer>
    </div>
  </section>
</template>
<style scoped>
.session-identity {
  position: relative; display: flex; flex: none; align-items: center; gap: 8px;
  min-height: 42px; padding: 2px 3px 2px 5px; border: 1px solid var(--ac-glass-line);
  border-radius: 12px; background: var(--ac-glass-control); color: var(--ac-ink);
  box-shadow: inset 0 1px var(--ac-glass-edge);
}
.session-avatar {
  display: grid; flex: none; place-items: center; width: 30px; height: 30px; border: 1px solid var(--ac-glass-line); border-radius: 9px;
  background: linear-gradient(150deg, var(--ac-accent-soft), var(--ac-glass-lilac)); color: var(--ac-link);
  font-size: 13px; font-weight: 720;
}
.session-username { display: grid; gap: 1px; min-width: 0; max-width: 136px; line-height: 1.2; }
.session-username strong { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 12px; font-weight: 650; }
.session-username small { color: var(--ac-muted); font-size: 11px; white-space: nowrap; }
.session-identity .session-exit {
  width: 36px; height: 34px; padding: 0; border: 0; border-radius: 8px; flex: none;
  color: var(--ac-muted); transition: transform 145ms var(--ac-ease);
}
.session-exit svg, .sign-in-reveal svg, .sign-in-submit svg { width: 17px; height: 17px; flex: none; }
.session-identity .session-exit:hover { background: var(--ac-glass-hover); color: var(--ac-ink); }
.session-error {
  display: flex; align-items: flex-start; gap: 8px; margin: 0; padding: 10px 12px; min-width: 0;
  border: 1px solid color-mix(in srgb, var(--ac-danger) 24%, var(--ac-border)); border-radius: 10px;
  background: var(--el-color-danger-light-9); color: var(--ac-danger);
  font-size: 13px; line-height: 1.55; overflow-wrap: anywhere;
}
.session-error svg { flex: none; width: 16px; height: 16px; margin-top: 2px; }
.session-identity .session-error {
  position: absolute; inset: auto 0 auto auto; top: calc(100% + 9px);
  width: min(350px, calc(100vw - 24px)); z-index: 4; box-shadow: var(--ac-shadow-float);
}
.session-login {
  display: grid; grid-template: 'header header' auto 'art form' 1fr / minmax(0, 1.08fr) minmax(0, 1fr);
  align-items: center; gap: 5px clamp(28px, 5.3vw, 74px); width: min(100%, 1040px); min-height: 540px; overflow: clip;
  padding: 24px clamp(26px, 4vw, 50px) 29px; border: 1px solid var(--ac-glass-line); border-radius: 29px;
  background: radial-gradient(ellipse at 24% 64%, color-mix(in srgb, var(--ac-glass-sky) 63%, transparent), transparent 54%),
              radial-gradient(ellipse at 8% 6%, color-mix(in srgb, var(--ac-glass-lilac) 49%, transparent), transparent 50%),
              linear-gradient(146deg, var(--ac-glass-face), var(--ac-surface) 77%);
  box-shadow: inset 0 1px var(--ac-glass-edge), 0 2px 6px #192d5210, 0 24px 60px #1427511b;
}
.sign-in-header { grid-area: header; z-index: 1; display: flex; align-items: center; justify-content: space-between; gap: 10px; }
.sign-in-brand-label { display: flex; align-items: center; gap: 11px; min-width: 0; color: var(--ac-muted); font-size: 13px; font-weight: 590; }
.sign-in-brand-label img {
  flex: none; width: 36px; height: 36px; border: 1px solid var(--ac-glass-line); border-radius: 10px;
  box-shadow: inset 0 1px var(--ac-glass-edge), 0 4px 9px #11214424;
}
.sign-in-content { position: relative; grid-area: form; min-width: 0; padding: 18px 0 11px; }
.sign-in-tools :deep(.theme-toggle) {
  min-height: 36px; margin: 0; padding: 0 9px; border-color: var(--ac-glass-line); border-radius: 9px;
  background: var(--ac-glass-control); color: var(--ac-muted); transition: transform 145ms var(--ac-ease);
}
.sign-in-tools :deep(.theme-toggle:hover) { background: var(--ac-glass-hover); color: var(--ac-ink); }
.sign-in-tools :deep(.theme-toggle svg) { transform: none; transition: none; }
.sign-in-body h1 { margin: 0 0 27px; color: var(--ac-ink); font-size: clamp(26px, 3vw, 38px); font-weight: 715; line-height: 1.15; letter-spacing: -.035em; }
.sign-in-fields { display: grid; gap: 15px; }
.sign-in-field { display: grid; gap: 7px; min-width: 0; }
.sign-in-field label { color: var(--ac-ink); font-size: 13px; font-weight: 640; }
.sign-in-field :deep(.el-input__wrapper) {
  position: relative; min-height: 48px; padding: 0 11px; border-radius: 11px; background: var(--ac-glass-control);
  box-shadow: inset 0 0 0 1px var(--ac-glass-line), 0 2px 3px #152c5210; transition: none;
}
.sign-in-field :deep(.el-input__wrapper)::after {
  content: ''; position: absolute; inset: 0; border-radius: inherit; pointer-events: none;
  box-shadow: inset 0 0 0 2px var(--ac-link), 0 0 0 3px var(--ac-accent-soft);
  opacity: 0; transition: opacity 150ms var(--ac-ease);
}
.sign-in-field :deep(.el-input__wrapper:focus-within)::after { opacity: 1; }
.sign-in-field :deep(.el-input__inner) { font-size: 16px; }
.sign-in-field :deep(.el-input__prefix) { color: var(--ac-muted); }
.sign-in-field :deep(.el-input__prefix svg) { width: 17px; height: 17px; }
.sign-in-field :deep(.el-input__suffix) { margin-inline-end: -8px; }
.sign-in-reveal {
  display: grid; place-items: center; width: 36px; height: 36px; padding: 0; border: 0; border-radius: 8px;
  color: var(--ac-muted); background: transparent; cursor: pointer; transition: transform 145ms var(--ac-ease);
}
.sign-in-reveal:disabled { cursor: default; }
.sign-in-reveal:hover:not(:disabled), .sign-in-reveal[aria-pressed=true] { color: var(--ac-link); background: var(--ac-accent-soft); }
.sign-in-reveal:focus-visible { outline-offset: -2px; }
.sign-in-fields .sign-in-submit {
  position: relative; overflow: hidden; width: 100%; min-height: 48px; margin: 2px 0 0; border-radius: 11px;
  font-size: 15px; font-weight: 670; transition: transform 145ms var(--ac-ease);
}
.sign-in-submit:not(:disabled), .sign-in-submit[data-pending]:disabled {
  color: #fff; border-color: #172338;
  background: linear-gradient(180deg, #2d3e5c 0%, #1c283e 100%);
  box-shadow: inset 0 1px 0 rgb(255 255 255 / 22%), 0 6px 18px rgb(22 36 66 / 20%);
}
:global(html.dark) .sign-in-submit:not(:disabled), :global(html.dark) .sign-in-submit[data-pending]:disabled {
  color: #111d33; border-color: rgb(255 255 255 / 45%);
  background: linear-gradient(180deg, #eef4ff 0%, #d8e5ff 100%);
  box-shadow: inset 0 1px 0 rgb(255 255 255 / 88%), 0 6px 20px rgb(148 184 255 / 18%);
}
.sign-in-submit[data-pending]:disabled { cursor: progress; }
.sign-in-submit[data-pending]::after {
  content: ''; position: absolute; inset: 0; pointer-events: none;
  background: linear-gradient(110deg, transparent 26%, #ffffff73, transparent 73%);
  animation: sign-in-sweep 180ms var(--ac-ease) both;
}
@keyframes sign-in-sweep {
  from { transform: translateX(-65%); opacity: .7; }
  to { transform: translateX(64%); opacity: 0; }
}
.sign-in-submit :deep(span) { gap: 8px; }
.sign-in-pending-dot { width: 7px; height: 7px; border-radius: 50%; background: currentColor; box-shadow: 0 0 8px #bde0ff; }
.sign-in-feedback { min-height: 50px; padding-top: 9px; }
.sign-in-feedback .session-error { padding-block: 7px; }
.sign-in-announcement { position: absolute; width: 1px; height: 1px; margin: -1px; overflow: hidden; clip-path: inset(50%); }
.sign-in-restoring, .sign-in-notice { margin: 0; color: var(--ac-muted); font-size: 13px; line-height: 1.55; }
.sign-in-restoring { min-height: 245px; padding-top: 5px; }
.sign-in-notice { padding-block: 6px; }
.sign-in-footer { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 5px 12px; padding-top: 10px; border-top: 1px solid var(--ac-border); }
.sign-in-session { display: flex; align-items: center; gap: 4px; color: var(--ac-muted); font-size: 12px; }
.sign-in-retry { margin: 0; padding: 0 8px; }
.session-exit:active:not(:disabled), .sign-in-reveal:active:not(:disabled),
.sign-in-submit:active:not(:disabled), .sign-in-tools :deep(.theme-toggle:active) { transform: scale(.975); }
@media (max-width: 1100px) { .session-username { max-width: 105px; } }
@media (max-width: 760px) {
  .session-login {
    grid-template: 'header' auto 'art' auto 'form' auto / minmax(0, 1fr);
    gap: 0; max-width: 443px; min-height: 0; padding: 14px 19px 11px; border-radius: 23px;
    background: radial-gradient(ellipse at 50% 22%, color-mix(in srgb, var(--ac-glass-sky) 61%, transparent), transparent 48%),
                linear-gradient(150deg, var(--ac-glass-face), var(--ac-surface) 76%);
  }
  .sign-in-brand-label { gap: 8px; font-size: 12px; }
  .sign-in-brand-label img { width: 32px; height: 32px; border-radius: 8px; }
  .sign-in-content { padding-block: 0; }
  .sign-in-body h1 { margin-bottom: 23px; }
  .sign-in-reveal, .sign-in-retry, .sign-in-tools :deep(.theme-toggle),
  .sign-in-session :deep(.info-hint), .session-identity .session-exit { min-width: 44px; min-height: 44px; }
  .session-identity { gap: 6px; padding-block: 0; }
  .session-avatar { display: none; }
  .session-username { max-width: 86px; }
}
@media (max-width: 380px) { .session-username { max-width: 66px; } }
@media (prefers-reduced-motion: reduce) {
  .session-exit, .sign-in-reveal, .sign-in-submit, .sign-in-tools :deep(.theme-toggle),
  .sign-in-field :deep(.el-input__wrapper)::after {
    transition: none; transform: none;
  }
  .sign-in-submit[data-pending]::after { animation: none; opacity: 0; }
}
</style>
