import { flushPromises, mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import DangerConfirmDialog from './DangerConfirmDialog.vue'

describe('DangerConfirmDialog', () => {
  it('starts with cancellation focused and confirms only the explicit action', async () => {
    const prototype = HTMLDialogElement.prototype
    const originalShow = Object.getOwnPropertyDescriptor(prototype, 'showModal')
    const originalClose = Object.getOwnPropertyDescriptor(prototype, 'close')
    Object.defineProperty(prototype, 'showModal', {
      configurable: true,
      value(this: HTMLDialogElement) { this.open = true },
    })
    Object.defineProperty(prototype, 'close', {
      configurable: true,
      value(this: HTMLDialogElement) { this.open = false },
    })
    const trigger = document.createElement('button')
    document.body.append(trigger)
    trigger.focus()
    const wrapper = mount(DangerConfirmDialog, { attachTo: document.body })
    const options = { title: '停用用户组', message: '示例影响说明', confirmLabel: '确认停用' }
    try {
      const canceled = wrapper.vm.confirm(options)
      await flushPromises()
      const dialog = wrapper.get('dialog')
      expect(dialog.element.open).toBe(true)
      expect(document.activeElement).toBe(dialog.get('button.secondary-button').element)
      await dialog.trigger('cancel')
      await expect(canceled).resolves.toBe(false)
      expect(document.activeElement).toBe(trigger)

      const confirmed = wrapper.vm.confirm(options)
      await flushPromises()
      await wrapper.get('button.danger-button').trigger('click')
      await expect(confirmed).resolves.toBe(true)
      expect(wrapper.find('dialog').exists()).toBe(false)
    } finally {
      wrapper.unmount()
      trigger.remove()
      if (originalShow) Object.defineProperty(prototype, 'showModal', originalShow)
      else Reflect.deleteProperty(prototype, 'showModal')
      if (originalClose) Object.defineProperty(prototype, 'close', originalClose)
      else Reflect.deleteProperty(prototype, 'close')
    }
  })
})
