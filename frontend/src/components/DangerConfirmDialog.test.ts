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
    const options = {
      title: '停用用户组', message: '示例影响说明', confirmLabel: '确认停用',
      target: '示例用户组', production: true,
    }
    try {
      const canceled = wrapper.vm.confirm(options)
      await flushPromises()
      const dialog = wrapper.get('dialog')
      expect(dialog.element.open).toBe(true)
      expect(dialog.attributes('role')).toBe('alertdialog')
      expect(dialog.attributes('aria-modal')).toBe('true')
      expect(dialog.get('.confirmation-target').text()).toContain('示例用户组')
      expect(dialog.get('.confirmation-production-warning').text()).toContain('这是生产环境')
      expect(dialog.attributes('aria-describedby')?.split(' ')).toContain(dialog.get('.confirmation-target').attributes('id'))
      expect(document.activeElement).toBe(dialog.get('button.secondary-button').element)
      await dialog.trigger('cancel')
      await expect(canceled).resolves.toBe(false)
      expect(document.activeElement).toBe(trigger)

      const confirmed = wrapper.vm.confirm(options)
      await flushPromises()
      await wrapper.get('button.primary-button.danger-button').trigger('click')
      await expect(confirmed).resolves.toBe(true)
      expect(wrapper.find('dialog').exists()).toBe(false)

      const neutral = wrapper.vm.confirm({ ...options, tone: 'default', production: false })
      await flushPromises()
      expect(wrapper.find('button.danger-button').exists()).toBe(false)
      expect(wrapper.find('.confirmation-production-warning').exists()).toBe(false)
      await wrapper.get('button.primary-button').trigger('click')
      await expect(neutral).resolves.toBe(true)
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
