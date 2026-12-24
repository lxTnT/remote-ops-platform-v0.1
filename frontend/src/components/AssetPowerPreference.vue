<script setup lang="ts">
const enabled = defineModel<boolean>({ required: true })
defineProps<{ disabled?: boolean }>()
</script>

<template>
  <div class="full-width power-preference">
    <label class="checkbox-label">
      <input
        v-model="enabled"
        type="checkbox"
        data-testid="vm-power-enabled"
        :disabled="disabled"
      >
      自动启停此 Windows 虚拟机
    </label>
    <p class="muted">满足托管条件后，租约释放并持续空闲时关机，下次申请时开机。需要常开的资产可在资产详情中选择“常开”模式。</p>
  </div>
</template>

<style scoped>
.power-preference {
  margin-block: 0.75rem;
}
.power-preference label {
  display: flex;
  align-items: center;
  gap: 0.5rem;
}
.power-preference input {
  width: 1rem;
  height: 1rem;
  margin: 0;
}
.power-preference p {
  margin: 0.25rem 0 0 1.5rem;
  font-size: 0.875rem;
}
</style>
