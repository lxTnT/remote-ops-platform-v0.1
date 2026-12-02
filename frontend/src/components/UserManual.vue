<script setup lang="ts">
import { computed, nextTick, onMounted, ref, watch } from 'vue'

import { navigate } from '@/router'
import { manualChapters } from '@/userManualContent'

const props = defineProps<{
  audience: 'ADMIN' | 'OPERATOR'
  chapterId?: string
}>()

const search = ref('')
const manualHeading = ref<HTMLElement | null>(null)
const chapterHeading = ref<HTMLElement | null>(null)
const searchInput = ref<HTMLInputElement | null>(null)
const groups = [
  { audience: 'OPERATOR', label: '运维人员' },
  { audience: 'ADMIN', label: '管理员' },
] as const

function searchText(value: string): string {
  return value.normalize('NFKC').toLowerCase()
}

const allowedChapters = computed(() =>
  manualChapters.filter(({ audience }) => props.audience === 'ADMIN' || audience === 'OPERATOR'),
)
const matchingChapters = computed(() => {
  const query = searchText(search.value.trim())
  if (!query) return allowedChapters.value
  const terms = query.split(/\s+/)
  return allowedChapters.value.filter((chapter) => {
    const text = searchText(
      [chapter.title, chapter.summary, ...chapter.keywords, ...chapter.steps, chapter.tip ?? ''].join(' '),
    )
    return terms.every((term) => text.includes(term))
  })
})
const visibleGroups = computed(() =>
  groups.map((group) => ({
    ...group,
    chapters: matchingChapters.value.filter(({ audience }) => audience === group.audience),
  })).filter(({ chapters }) => chapters.length > 0),
)
const selectedChapter = computed(() =>
  matchingChapters.value.find(({ id }) => id === props.chapterId) ??
  matchingChapters.value.find(({ audience }) => audience === props.audience) ??
  matchingChapters.value[0],
)

function focusChapter(): void {
  void nextTick(() => {
    const heading = props.chapterId && chapterHeading.value ? chapterHeading.value : manualHeading.value
    heading?.focus({ preventScroll: true })
    heading?.scrollIntoView?.({ block: 'start' })
  })
}

function openChapter(chapterId: string): void {
  if (props.chapterId === chapterId) focusChapter()
  else navigate({ name: 'help', chapterId })
}

function clearSearch(): void {
  search.value = ''
  searchInput.value?.focus()
}

onMounted(focusChapter)
watch(() => props.chapterId, focusChapter)
</script>

<template>
  <section class="manual-page" aria-labelledby="manual-title">
    <div class="section-heading manual-heading">
      <h1 id="manual-title" ref="manualHeading" tabindex="-1">使用手册</h1>
    </div>
    <div class="manual-layout">
      <aside class="panel manual-sidebar" aria-label="手册导航">
        <div class="manual-search">
          <label class="control-field">
            搜索手册
            <input
              ref="searchInput"
              v-model="search"
              type="search"
              placeholder="例如：释放、授权、文件中转"
            >
          </label>
          <div v-if="search.trim()" class="manual-search-result">
            <span class="muted" role="status">找到 {{ matchingChapters.length }} 个章节</span>
            <button class="link-button" type="button" @click="clearSearch">清空搜索</button>
          </div>
        </div>
        <nav v-if="visibleGroups.length" class="manual-chapters" aria-label="手册章节">
          <section v-for="group in visibleGroups" :key="group.audience">
            <h2>{{ group.label }}</h2>
            <a
              v-for="chapter in group.chapters"
              :key="chapter.id"
              :href="`/help?chapter=${encodeURIComponent(chapter.id)}`"
              :aria-current="chapter.id === selectedChapter?.id ? 'location' : undefined"
              class="manual-chapter-link"
              @click.exact.prevent="openChapter(chapter.id)"
            >{{ chapter.title }}</a>
          </section>
        </nav>
      </aside>

      <article
        v-if="selectedChapter"
        class="panel manual-article"
        :data-chapter-id="selectedChapter.id"
        aria-labelledby="manual-chapter-title"
      >
        <h2 id="manual-chapter-title" ref="chapterHeading" tabindex="-1">{{ selectedChapter.title }}</h2>
        <p class="muted manual-summary">{{ selectedChapter.summary }}</p>
        <ol class="manual-steps">
          <li v-for="step in selectedChapter.steps" :key="step">{{ step }}</li>
        </ol>
        <p v-if="selectedChapter.tip" class="manual-tip">{{ selectedChapter.tip }}</p>
        <figure v-if="selectedChapter.image" class="manual-figure">
          <img :src="selectedChapter.image.src" :alt="selectedChapter.image.alt" decoding="async">
          <figcaption>{{ selectedChapter.image.caption }}</figcaption>
        </figure>
      </article>
      <div v-else class="panel manual-article">
        <h2>没有找到相关章节</h2>
        <p class="muted">试试功能名称或按钮文字。</p>
      </div>
    </div>
  </section>
</template>

<style scoped>
.manual-heading {
  margin-bottom: 18px;
}

.manual-heading h1,
.manual-article h2 {
  scroll-margin-top: 5.5rem;
}

.manual-layout {
  display: grid;
  grid-template-columns: minmax(13rem, 16rem) minmax(0, 1fr);
  align-items: start;
  gap: 18px;
}

.manual-sidebar {
  display: grid;
  gap: 16px;
  min-width: 0;
}

.manual-search-result {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: baseline;
  gap: 4px 8px;
  margin-top: 8px;
  font-size: 0.82rem;
}

.manual-search-result .link-button {
  padding-inline: 0;
}

.manual-chapters {
  display: grid;
  gap: 14px;
}

.manual-chapters h2 {
  margin: 0 0 5px;
  color: var(--fe-muted);
  font-size: 0.79rem;
}

.manual-chapter-link {
  display: block;
  padding: 7px 9px;
  border-radius: var(--fe-control-radius);
  color: var(--fe-ink);
  line-height: 1.45;
  text-decoration: none;
  overflow-wrap: anywhere;
}

.manual-chapter-link:hover,
.manual-chapter-link[aria-current='location'] {
  color: var(--fe-brand-strong);
  background: var(--fe-brand-soft);
}

.manual-chapter-link[aria-current='location'] {
  font-weight: 700;
}

.manual-article {
  min-width: 0;
  padding: clamp(16px, 2.5vw, 32px);
  overflow-wrap: anywhere;
}

.manual-article h2 {
  margin: 0 0 8px;
  font-size: 1.28rem;
}

.manual-summary {
  margin-top: 0;
}

.manual-steps {
  display: grid;
  gap: 0.55rem;
  margin: 1rem 0;
  padding-inline-start: 1.55rem;
  line-height: 1.6;
}

.manual-steps li {
  padding-inline-start: 0.25rem;
}

.manual-tip {
  padding: 10px 13px;
  border-inline-start: 3px solid var(--fe-brand);
  border-radius: 4px;
  background: var(--fe-brand-soft);
  line-height: 1.55;
}

.manual-figure {
  margin: 1.1rem 0 0;
}

.manual-figure img {
  display: block;
  max-width: 100%;
  height: auto;
  border: 1px solid var(--fe-border);
  border-radius: 8px;
}

.manual-figure figcaption {
  margin-top: 7px;
  color: var(--fe-muted);
  font-size: 0.8rem;
}

@media (max-width: 980px) {
  .manual-layout {
    grid-template-columns: minmax(0, 1fr);
  }

  .manual-chapters section {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 2px 6px;
  }

  .manual-chapters h2 {
    grid-column: 1 / -1;
  }
}

@media (max-width: 760px) {
  .manual-heading h1,
  .manual-article h2 {
    scroll-margin-top: 1rem;
  }
}
</style>
