/**
 * Resize observation without the "loop completed with undelivered
 * notifications" report.
 *
 * That message is not a failure: it means a ResizeObserver callback changed
 * layout again inside the same delivery, so the browser could not deliver the
 * new size in that pass. It is emitted as a window `error` event anyway, and a
 * global handler then shows it as a crash.
 *
 * The cause is always the same — writing layout (canvas size, scrollTop,
 * text-layer size) inside the callback. Deferring the write to the next frame
 * coalesces a burst of notifications into one update and keeps the callback
 * free of layout mutations.
 */

interface Frame {
  cancel: () => void
}

function nextFrame(run: () => void): Frame {
  if (typeof window.requestAnimationFrame === 'function') {
    const id = window.requestAnimationFrame(run)
    return { cancel: () => window.cancelAnimationFrame(id) }
  }
  const id = window.setTimeout(run, 16)
  return { cancel: () => window.clearTimeout(id) }
}

/**
 * Run `update` at most once per frame while `element`'s box changes.
 *
 * Returns a cleanup function; call it from the effect's teardown, so a pending
 * frame cannot fire after the observed node is gone.
 */
export function observeResize(element: Element, update: () => void): () => void {
  if (typeof ResizeObserver === 'undefined') return () => {}
  let pending: Frame | null = null
  const schedule = (): void => {
    if (pending !== null) return
    pending = nextFrame(() => {
      pending = null
      update()
    })
  }
  const observer = new ResizeObserver(schedule)
  observer.observe(element)
  return () => {
    observer.disconnect()
    pending?.cancel()
    pending = null
  }
}
