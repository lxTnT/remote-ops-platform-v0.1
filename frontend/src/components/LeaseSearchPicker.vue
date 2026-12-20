<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import type {
  AdminPlatformApi,
  LeaseField,
  LeaseOption,
  LeaseOptionQuery,
} from '@/api/admin'

const props = defineProps<{
  kind: LeaseField
  label: string
  hint: string
  text: string
  selected: boolean
  query: LeaseOptionQuery
  search: AdminPlatformApi['listLeaseOptions']
}>()
const emit = defineEmits<{
  edit: [text: string]
  select: [item: LeaseOption]
}>()
const id = computed(() => 'lease-choices-' + props.kind)
const opened = ref(false)
const loading = ref(false)
const failed = ref(false)
const choices = ref<LeaseOption[]>([])
const more = ref(false)
const index = ref(-1)
const input = ref<HTMLInputElement>()
let timer: ReturnType<typeof setTimeout> | undefined
let request: AbortController | undefined

function cancel() {
  clearTimeout(timer)
  request?.abort()
  loading.value = false
}
async function load() {
  if (!opened.value || !props.search) return
  const ctrl = new AbortController()
  request = ctrl
  loading.value = true
  failed.value = false
  try {
    const result = await props.search(
      {
        ...props.query,
        q: props.selected ? '' : props.text.trim(),
        offset: choices.value.length,
      },
      ctrl.signal,
    )
    if (ctrl.signal.aborted) return
    choices.value.push(...result.items)
    more.value = result.has_more
  } catch {
    if (!ctrl.signal.aborted) failed.value = true
  } finally {
    if (!ctrl.signal.aborted) loading.value = false
  }
}
function refresh(delay = 0) {
  cancel()
  choices.value = []
  index.value = -1
  failed.value = false
  more.value = false
  if (!opened.value) return
  if (!delay) void load()
  else {
    loading.value = true
    timer = setTimeout(load, delay)
  }
}
function open() {
  if (opened.value || !props.search) return
  opened.value = true
  refresh()
}
function close() {
  opened.value = false
  cancel()
}
function edit(value: string) {
  emit('edit', value)
  if (props.search) {
    opened.value = true
    refresh(220)
  }
}
function clearInput() {
  edit('')
  input.value?.focus()
}
function pick(option: LeaseOption) {
  close()
  emit('select', option)
}
function move(step: number) {
  open()
  const n = choices.value.length
  if (!n) return
  index.value =
    index.value < 0 ? (step > 0 ? 0 : n - 1) : (index.value + step + n) % n
  nextTick(() =>
    document
      .getElementById(id.value + '-' + index.value)
      ?.scrollIntoView?.({ block: 'nearest' }),
  )
}
function enter(event: KeyboardEvent) {
  if (event.isComposing) return
  const item = choices.value[index.value]
  if (opened.value && item) {
    event.preventDefault()
    pick(item)
  } else close()
}
watch(
  () => JSON.stringify(props.query),
  () => refresh(),
)
watch(
  () => props.selected,
  (value) => {
    if (value) close()
  },
)
onBeforeUnmount(cancel)
</script>

<template>
  <div
    class="control-field picker"
    @focusout="
      !($event.currentTarget as HTMLElement).contains(
        $event.relatedTarget as Node | null,
      ) && close()
    "
    @keydown.esc="close"
  >
    <label :for="id + '-input'">{{ label }}</label>
    <div class="input-box">
      <input
        :id="id + '-input'"
        ref="input"
        :data-testid="'lease-picker-' + kind"
        role="combobox"
        autocomplete="off"
        aria-autocomplete="list"
        :aria-expanded="opened"
        :aria-controls="opened ? id : undefined"
        :aria-activedescendant="
          opened && index >= 0 ? id + '-' + index : undefined
        "
        :value="text"
        :placeholder="hint"
        :maxlength="kind === 'user' ? 320 : 255"
        @focus="open"
        @click="open"
        @input="edit(($event.target as HTMLInputElement).value)"
        @keydown.down.prevent="move(1)"
        @keydown.up.prevent="move(-1)"
        @keydown.enter="enter"
      >
      <button
        v-if="text || selected"
        type="button"
        class="clear"
        :aria-label="'清除' + label"
        @mousedown.prevent
        @click="clearInput"
      >
        ×
      </button>
      <span v-else class="chevron" aria-hidden="true">⌄</span>
    </div>
    <div v-if="opened" class="choices">
      <div :id="id" role="listbox" :aria-label="label">
        <div
          v-for="(option, i) in choices"
          :id="id + '-' + i"
          :key="option.value"
          role="option"
          :aria-selected="index === i"
          @mousedown.prevent
          @click="pick(option)"
        >
          <strong>{{ option.label }}</strong>
          <small v-if="option.detail">{{ option.detail }}</small>
        </div>
      </div>
      <div v-if="loading" class="note" role="status">正在查找…</div>
      <button
        v-else-if="failed || more"
        type="button"
        class="more"
        @mousedown.prevent
        @click="load"
      >
        {{ failed ? '候选项加载失败，点击重试' : '加载更多' }}
      </button>
      <div v-else-if="!choices.length" class="note" role="status">
        没有匹配的租约，可更换关键词。
      </div>
    </div>
  </div>
</template>

<style scoped>
.picker,
.input-box {
  position: relative;
  min-width: 0;
}
.input-box input {
  padding-right: 34px;
  max-width: none;
}
.clear,
.chevron {
  position: absolute;
  right: 3px;
  top: 50%;
  transform: translateY(-50%);
  width: 30px;
  text-align: center;
  color: var(--fe-text-secondary);
}
.chevron {
  pointer-events: none;
}
.clear,
.more {
  background: transparent;
  border: none;
  cursor: pointer;
  padding: 5px;
  min-height: 28px;
}
.clear {
  font-size: 18px;
}
.choices {
  position: absolute;
  top: calc(100% + 4px);
  left: 0;
  z-index: 12;
  width: 100%;
  background: white;
  border: 1px solid var(--fe-border);
  border-radius: 9px;
  box-shadow: 0 8px 24px #163c5521;
  max-height: min(300px, 42vh);
  overflow: auto;
  padding: 4px;
}
[role='option'],
.note {
  padding: 9px 10px;
  border-radius: 6px;
  overflow-wrap: anywhere;
}
[role='option'] {
  cursor: pointer;
}
[role='option']:hover,
[aria-selected='true'],
.clear:hover {
  background: var(--fe-surface-soft);
}
small {
  display: block;
  margin-top: 3px;
  color: var(--fe-text-secondary);
}
.more {
  width: 100%;
  color: #086b66;
}
</style>
