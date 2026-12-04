/**
 * Covers `observeResize` (../resize.ts).
 *
 * The contract it protects: the update callback must never run inside the
 * observer's own delivery. A callback that writes layout there makes the
 * browser report "ResizeObserver loop completed with undelivered
 * notifications", which the app surfaced as an uncaught error. A burst of
 * notifications must also coalesce into one update, and teardown must not fire
 * a pending update after the node is gone.
 */
import { afterEach, describe, expect, it, vi } from 'vitest'

import { observeResize } from '../resize'

class FakeResizeObserver {
  static instances: FakeResizeObserver[] = []

  observed: Element[] = []
  disconnected = false

  constructor(readonly callback: ResizeObserverCallback) {
    FakeResizeObserver.instances.push(this)
  }

  observe(target: Element): void {
    this.observed.push(target)
  }

  disconnect(): void {
    this.disconnected = true
  }

  unobserve(): void {}

  /** Deliver one notification the way the browser does: synchronously. */
  notify(): void {
    this.callback([], this)
  }
}

/** Frames are queued rather than run, so "inside delivery" stays observable. */
let queued: FrameRequestCallback[] = []

const flushFrames = (): void => {
  const pending = queued
  queued = []
  for (const callback of pending) callback(0)
}

const installFakes = (): void => {
  FakeResizeObserver.instances = []
  queued = []
  vi.stubGlobal('ResizeObserver', FakeResizeObserver)
  vi.stubGlobal('requestAnimationFrame', (callback: FrameRequestCallback) => {
    queued.push(callback)
    return queued.length
  })
  vi.stubGlobal('cancelAnimationFrame', () => {
    queued = []
  })
}

describe('observeResize', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('defers the update outside the observer delivery and coalesces a burst', () => {
    installFakes()
    const target = document.createElement('div')
    const update = vi.fn()

    const stop = observeResize(target, update)
    const [observer] = FakeResizeObserver.instances
    expect(observer.observed).toEqual([target])

    observer.notify()
    observer.notify()
    observer.notify()
    expect(update).not.toHaveBeenCalled()

    flushFrames()
    expect(update).toHaveBeenCalledTimes(1)

    // A later notification schedules its own frame again.
    observer.notify()
    flushFrames()
    expect(update).toHaveBeenCalledTimes(2)

    stop()
  })

  it('does not run the callback after teardown', () => {
    installFakes()
    const update = vi.fn()

    const stop = observeResize(document.createElement('div'), update)
    FakeResizeObserver.instances[0].notify()
    stop()

    flushFrames()
    expect(update).not.toHaveBeenCalled()
    expect(FakeResizeObserver.instances[0].disconnected).toBe(true)
  })

  it('still runs the callback when the frame queue is unavailable', () => {
    installFakes()
    vi.stubGlobal('requestAnimationFrame', undefined)
    vi.useFakeTimers()
    const update = vi.fn()

    const stop = observeResize(document.createElement('div'), update)
    FakeResizeObserver.instances[0].notify()
    expect(update).not.toHaveBeenCalled()

    vi.runAllTimers()
    expect(update).toHaveBeenCalledTimes(1)

    stop()
    vi.useRealTimers()
  })
})
