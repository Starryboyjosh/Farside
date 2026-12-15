import { afterEach, describe, expect, it, vi } from 'vitest'
import { createProfileStoreGuard, MINIMUM_PROFILE_STORE_FREE_BYTES } from './profile_store_guard'

afterEach(() => vi.useRealTimers())

describe('profile-store space guard', () => {
  it('stops the validated browser and fails teardown when the reserve is crossed', async () => {
    vi.useFakeTimers()
    let freeBytes = MINIMUM_PROFILE_STORE_FREE_BYTES + 1
    const stopBrowser = vi.fn()
    const guard = createProfileStoreGuard('/tmp/profile-store', 'container-id', {
      readFreeBytes: () => freeBytes,
      stopBrowser,
    })

    freeBytes = MINIMUM_PROFILE_STORE_FREE_BYTES - 1
    await vi.advanceTimersByTimeAsync(1_000)

    expect(stopBrowser).toHaveBeenCalledExactlyOnceWith('container-id')
    expect(guard.check).toThrow(/must retain at least 1 GiB free/)
    expect(guard.close).toThrow(/must retain at least 1 GiB free/)
  })

  it('stops the browser when free-space measurement fails', () => {
    const stopBrowser = vi.fn()
    const guard = () => createProfileStoreGuard('/tmp/profile-store', 'container-id', {
      readFreeBytes: () => { throw new Error('statfs failed') },
      stopBrowser,
    })

    expect(guard).toThrow(/free-space measurement failed/)
    expect(stopBrowser).toHaveBeenCalledExactlyOnceWith('container-id')
  })

  it('surfaces a failure to stop the browser', () => {
    const guard = () => createProfileStoreGuard('/tmp/profile-store', 'container-id', {
      readFreeBytes: () => 0,
      stopBrowser: () => { throw new Error('docker unavailable') },
    })

    expect(guard).toThrow(/failed to stop the validated disposable browser/)
  })

  it('keeps the browser running when the reserved space is available', () => {
    const stopBrowser = vi.fn()
    const guard = createProfileStoreGuard('/tmp/profile-store', 'container-id', {
      readFreeBytes: () => MINIMUM_PROFILE_STORE_FREE_BYTES,
      stopBrowser,
    })

    expect(guard.check).not.toThrow()
    expect(guard.close).not.toThrow()
    expect(stopBrowser).not.toHaveBeenCalled()
  })
})
