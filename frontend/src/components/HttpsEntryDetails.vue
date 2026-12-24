<script setup lang="ts">
import type { HttpsEntry } from '@/api/settings'
import { formatApiDateTime } from '@/dateTime'
import {
  certificateStatus,
  httpsAddress,
  httpsMessage,
} from '@/httpsCertificate'

defineProps<{ entry: HttpsEntry; draft?: boolean }>()
const dnsLabels = {
  MATCH: '解析一致',
  MISMATCH: '解析不一致',
  UNKNOWN: '解析待确认',
  IP: 'IP 直连',
}
</script>

<template>
  <div class="entry">
    <div class="address">
      <strong>{{ httpsAddress(entry.host) }}</strong>
      <span
        class="status-pill"
        :class="`tone-${certificateStatus(entry).tone}`"
      >
        {{ certificateStatus(entry).label }}
      </span>
    </div>
    <dl>
      <div>
        <dt>证书名称</dt>
        <dd>{{ entry.subject || '待核实' }}</dd>
      </div>
      <div>
        <dt>签发机构</dt>
        <dd>{{ entry.issuer || '待核实' }}</dd>
      </div>
      <div>
        <dt>到期时间</dt>
        <dd>
          {{
            entry.expires_at ? formatApiDateTime(entry.expires_at) : '待核实'
          }}
        </dd>
      </div>
      <div>
        <dt>DNS 检测</dt>
        <dd>{{ dnsLabels[entry.dns] ?? '待核实' }}</dd>
      </div>
      <div>
        <dt>最近核验</dt>
        <dd>
          {{
            entry.observed_at
              ? formatApiDateTime(entry.observed_at)
              : '暂无核验记录'
          }}
        </dd>
      </div>
      <div v-if="draft">
        <dt>保存时间</dt>
        <dd>
          {{ entry.created_at ? formatApiDateTime(entry.created_at) : '暂无' }}
        </dd>
      </div>
    </dl>
    <details>
      <summary>证书详情</summary>
      <dl>
        <div>
          <dt>适用域名与 IP</dt>
          <dd>{{ entry.domains.join('、') || '待核实' }}</dd>
        </div>
        <div>
          <dt>SHA-256 指纹</dt>
          <dd>{{ entry.fingerprint || '待核实' }}</dd>
        </div>
      </dl>
    </details>
    <ul v-if="entry.checks.length" class="form-error">
      <li v-for="code in entry.checks" :key="code">{{ httpsMessage(code) }}</li>
    </ul>
  </div>
</template>

<style scoped>
.entry {
  overflow-wrap: anywhere;
}
.address {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 0.5rem;
  margin: 0.6rem 0 0.9rem;
}
.address strong {
  color: var(--fe-brand);
  font-size: 1.1rem;
}
dl {
  display: grid;
  gap: 10px;
  margin: 0.5rem 0 0.85rem;
}
dl > div {
  display: grid;
  grid-template-columns: 6.5rem minmax(0, 1fr);
  gap: 0.5rem;
}
dt {
  color: var(--fe-muted);
}
dd {
  margin: 0;
}
summary {
  width: fit-content;
  font-size: 0.88rem;
  color: var(--fe-brand);
  cursor: pointer;
}
ul {
  padding-left: 1.25rem;
  margin-bottom: 0;
}
@media (max-width: 480px) {
  dl > div {
    grid-template-columns: 1fr;
    gap: 2px;
  }
}
</style>
