import { describe, expect, it } from 'vitest'

import { ApiError } from '@/api/platform'
import {
  clearEnterOperationKey,
  getOrCreateEnterOperationKey,
  workspaceErrorMessage,
} from './workspaceFlow'

describe('workspaceErrorMessage', () => {
  it('redacts unknown Error details into a stable user category', () => {
    expect(workspaceErrorMessage(new Error('private upstream detail'))).toBe(
      '远程工作空间操作失败，请稍后重试。',
    )
  })

  it('redacts unknown API errors according to status', () => {
    expect(
      workspaceErrorMessage(
        new ApiError(409, 'UNMAPPED_INTERNAL_CODE', 'private server detail'),
      ),
    ).toBe('当前工作空间状态发生变化，请刷新后重试。')
  })

  it('creates a UUID-shaped stable key for Gateway reconnect retries', () => {
    sessionStorage.clear()
    clearEnterOperationKey('lease-redacted')
    const first = getOrCreateEnterOperationKey('lease-redacted')
    const second = getOrCreateEnterOperationKey('lease-redacted')
    expect(first).toBe(second)
    expect(first).toMatch(
      /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i,
    )
    expect(sessionStorage.length).toBe(0)
    clearEnterOperationKey('lease-redacted')
  })
})
