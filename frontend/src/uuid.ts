/**
 * Generate an RFC 4122 version 4 UUID using browser-provided cryptography.
 *
 * A UUID is used as a Gateway idempotency/reconnect key. Falling back to
 * time or non-cryptographic randomness would make retries ambiguous and is
 * therefore a hard failure rather than an implicit downgrade.
 */
export const SECURE_UUID_UNAVAILABLE = 'SECURE_UUID_UNAVAILABLE'

export class SecureUuidError extends Error {
  readonly code = SECURE_UUID_UNAVAILABLE

  constructor() {
    super('Secure UUID generation is unavailable')
    this.name = 'SecureUuidError'
  }
}

function formatUuid(bytes: Uint8Array): string {
  const hex = Array.from(bytes, (value) => value.toString(16).padStart(2, '0'))
  return [
    hex.slice(0, 4).join(''),
    hex.slice(4, 6).join(''),
    hex.slice(6, 8).join(''),
    hex.slice(8, 10).join(''),
    hex.slice(10, 16).join(''),
  ].join('-')
}

export function createUuid(): string {
  const cryptoApi = globalThis.crypto
  if (typeof cryptoApi?.randomUUID === 'function') {
    return cryptoApi.randomUUID()
  }
  if (typeof cryptoApi?.getRandomValues === 'function') {
    const bytes = new Uint8Array(16)
    cryptoApi.getRandomValues(bytes)
    bytes[6] = (bytes[6] & 0x0f) | 0x40
    bytes[8] = (bytes[8] & 0x3f) | 0x80
    return formatUuid(bytes)
  }
  throw new SecureUuidError()
}
