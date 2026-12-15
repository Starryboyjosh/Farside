import { useEffect, useRef, useState } from 'react'

/** A small editable Count Up pattern for the active tab count. */
export function TabCount({ count }: { count: number }) {
  const [displayCount, setDisplayCount] = useState(count)
  const previousCount = useRef(count)

  useEffect(() => {
    const previous = previousCount.current
    previousCount.current = count
    if (previous === count) return

    const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches
    if (reducedMotion) {
      setDisplayCount(count)
      return
    }

    const startedAt = performance.now()
    let frame = 0
    const duration = 180
    const step = (now: number) => {
      const progress = Math.min(1, (now - startedAt) / duration)
      const eased = 1 - Math.pow(1 - progress, 3)
      setDisplayCount(Math.round(previous + (count - previous) * eased))
      if (progress < 1) frame = window.requestAnimationFrame(step)
    }
    frame = window.requestAnimationFrame(step)
    return () => window.cancelAnimationFrame(frame)
  }, [count])

  return <output className="tab-count" data-testid="tab-count" aria-label="Open tabs" aria-live="polite">
    <span className="sr-only">{count} open tabs</span>
    <span aria-hidden="true">{displayCount}</span>
  </output>
}
