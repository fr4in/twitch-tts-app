export type DockSlot = 'left' | 'right' | 'top' | 'bottom'

export interface Box {
  top: number
  left: number
  width: number
  height: number
}

export interface Size {
  width: number
  height: number
}

export const ZONE_SIDE = 180
export const ZONE_STRIP = 100

export const SIDE_MIN = 220
export const SIDE_MAX = 460
export const STRIP_MIN = 80
export const STRIP_MAX = 460

export const FLOAT_MIN_W = 240
export const FLOAT_MIN_H = 80
export const FLOAT_MAX_W = 600
export const FLOAT_MAX_H = 640

export function clamp(value: number, min: number, max: number): number {
  return Math.max(min, Math.min(max, value))
}

export function detectZone(
  rect: { left: number; top: number; width: number; height: number },
  x: number,
  y: number,
): DockSlot | null {
  const right = rect.left + rect.width
  const bottom = rect.top + rect.height
  if (x < rect.left || x > right || y < rect.top || y > bottom) return null
  const candidates: { slot: DockSlot; score: number }[] = []
  const left = x - rect.left
  const rightDist = right - x
  const top = y - rect.top
  const bottomDist = bottom - y
  if (left <= ZONE_SIDE) candidates.push({ slot: 'left', score: left / ZONE_SIDE })
  if (rightDist <= ZONE_SIDE) candidates.push({ slot: 'right', score: rightDist / ZONE_SIDE })
  if (top <= ZONE_STRIP) candidates.push({ slot: 'top', score: top / ZONE_STRIP })
  if (bottomDist <= ZONE_STRIP) candidates.push({ slot: 'bottom', score: bottomDist / ZONE_STRIP })
  if (candidates.length === 0) return null
  candidates.sort((a, b) => a.score - b.score)
  return candidates[0].slot
}

export function clampFloatingBox(box: Box, bounds: Size): Box {
  const maxWidth = Math.max(FLOAT_MIN_W, Math.min(FLOAT_MAX_W, bounds.width))
  const maxHeight = Math.max(FLOAT_MIN_H, Math.min(FLOAT_MAX_H, bounds.height))
  const width = clamp(Math.round(box.width), FLOAT_MIN_W, maxWidth)
  const height = clamp(Math.round(box.height), FLOAT_MIN_H, maxHeight)
  const left = clamp(Math.round(box.left), 0, Math.max(0, bounds.width - width))
  const top = clamp(Math.round(box.top), 0, Math.max(0, bounds.height - height))
  return { top, left, width, height }
}
