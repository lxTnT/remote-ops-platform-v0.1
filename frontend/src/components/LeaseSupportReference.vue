<script setup lang="ts">
/* eslint-disable vue/html-self-closing */
import { computed, nextTick, ref, watch } from 'vue'
import {
  formatWorkspaceSupportReport,
  type WorkspaceSupportReport,
} from '@/workspaceSupportReport'

const props = defineProps<{ report: WorkspaceSupportReport }>()

const reference = computed(() => props.report.leaseId)
const reportText = computed(() => formatWorkspaceSupportReport(props.report))
const input = ref<HTMLInputElement | null>(null)
const manualReport = ref<HTMLTextAreaElement | null>(null)
const showManualReport = ref(false)
const copyStatus = ref('')
const referenceCopyStatus = ref('')
let copyAttempt = 0

watch(() => props.report, () => {
  copyStatus.value = ''
  referenceCopyStatus.value = ''
  showManualReport.value = false
})

async function copy(kind: 'reference' | 'report'): Promise<void> {
  const report = props.report
  const attempt = ++copyAttempt
  const isCurrent = () => props.report === report && attempt === copyAttempt
  const value = kind === 'reference' ? reference.value : reportText.value
  if (!value) return

  const status = kind === 'reference' ? referenceCopyStatus : copyStatus
  copyStatus.value = ''
  referenceCopyStatus.value = ''
  showManualReport.value = false
  try {
    await navigator.clipboard.writeText(value)
    if (isCurrent()) {
      status.value = kind === 'reference' ? '已复制租约编号。' : '已复制报障信息。'
    }
  } catch {
    if (!isCurrent()) return
    if (kind === 'reference') {
      input.value?.focus()
      input.value?.select()
      status.value = '请手动复制选中的租约编号。'
    } else {
      status.value = '请手动复制选中的报障信息。'
      showManualReport.value = true
      await nextTick()
      if (!isCurrent()) return
      manualReport.value?.focus()
      manualReport.value?.select()
    }
  }
}
</script>

<template>
  <div class="workspace-support-actions">
    <p v-if="report.action !== 'acquire'" class="muted support-outcome">
      {{
        report.outcome === 'rejected'
          ? '请求已拒绝。'
          : '操作结果待确认，请先核对当前会话状态。'
      }}
    </p>
    <div v-if="reference" class="lease-support-reference" data-testid="lease-support-reference">
      <label>
        租约编号
        <input ref="input" type="text" readonly :value="reference" aria-label="租约编号" />
      </label>
      <button class="secondary-button" type="button" @click="copy('reference')">
        复制租约编号
      </button>
      <span v-if="referenceCopyStatus" role="status">{{ referenceCopyStatus }}</span>
    </div>
    <button
      class="secondary-button"
      type="button"
      data-testid="copy-workspace-report"
      @click="copy('report')"
    >
      复制报障信息
    </button>
    <span v-if="copyStatus" role="status">{{ copyStatus }}</span>
    <details v-if="report.code" class="support-diagnostics">
      <summary>诊断信息</summary>
      <p class="muted">错误码 {{ report.code }}</p>
    </details>
    <label v-if="showManualReport" class="manual-report">
      报障信息
      <textarea
        ref="manualReport"
        :value="reportText"
        data-testid="workspace-report-manual"
        readonly
        rows="5"
      />
    </label>
  </div>
</template>

<style scoped>
.workspace-support-actions,
.lease-support-reference {
  display: flex;
  flex-wrap: wrap;
  align-items: end;
  gap: 0.5rem;
}
.lease-support-reference {
  flex: 1 1 23rem;
}
.support-outcome {
  flex-basis: 100%;
  margin: 0;
}
.manual-report {
  display: grid;
  flex-basis: 100%;
}
.support-diagnostics {
  flex-basis: 100%;
}
.support-diagnostics p {
  margin: 0.25rem 0 0;
  overflow-wrap: anywhere;
}
.lease-support-reference label {
  display: grid;
  flex: 1 1 14rem;
  min-width: 0;
}
.lease-support-reference input {
  width: 100%;
}
</style>
