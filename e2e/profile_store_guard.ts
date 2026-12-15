export const MINIMUM_PROFILE_STORE_FREE_BYTES = 1024 * 1024 * 1024

export type ProfileStoreGuardDependencies = {
  readFreeBytes: (store: string) => number
  stopBrowser: (browserId: string) => void
  pollIntervalMs?: number
}

export function createProfileStoreGuard(
  store: string,
  browserId: string,
  dependencies: ProfileStoreGuardDependencies,
) {
  let failure: Error | undefined
  const failClosed = (reason: string, cause?: unknown): never => {
    try {
      dependencies.stopBrowser(browserId)
    } catch (error) {
      throw new Error(`${reason}; failed to stop the validated disposable browser`, { cause: error })
    }
    throw new Error(`${reason}; validated disposable browser was stopped`, cause === undefined ? undefined : { cause })
  }

  const check = () => {
    if (failure) throw failure
    let freeBytes: number
    try {
      freeBytes = dependencies.readFreeBytes(store)
    } catch (error) {
      failure = new Error('profile acceptance stopped after profile-store free-space measurement failed')
      failClosed(failure.message, error)
    }
    if (freeBytes < MINIMUM_PROFILE_STORE_FREE_BYTES) {
      failure = new Error('profile acceptance stopped: dedicated ext4 store must retain at least 1 GiB free')
      failClosed(failure.message)
    }
  }

  check()
  const timer = setInterval(() => {
    try { check() } catch { /* Retain the failure for the next foreground check. */ }
  }, dependencies.pollIntervalMs ?? 1_000)
  timer.unref?.()

  return {
    check,
    close: () => {
      clearInterval(timer)
      if (failure) throw failure
    },
  }
}
