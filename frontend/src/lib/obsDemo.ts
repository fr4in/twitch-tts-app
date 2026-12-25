export type DockSlot = 'left' | 'right' | 'top' | 'bottom' | 'bottom-row'

export interface Box {
  top: number
  left: number
  width: number
  height: number
}

export interface ZoneRect {
  left: number
  top: number
  width: number
  height: number
}

export type DockZoneMap = Record<DockSlot, ZoneRect>

export interface Size {
  width: number
  height: number
}

export interface ResizeDir {
  h: -1 | 0 | 1
  v: -1 | 0 | 1
}

export const ZONE_SIDE = 180
export const ZONE_STRIP = 100

export const SIDE_MIN = 220
export const SIDE_MAX = 460
export const STRIP_MIN = 80
export const STRIP_MAX = 460
export const BOTTOM_ROW_MIN = 240
export const BOTTOM_ROW_MAX = 520

export const FLOAT_MIN_W = 240
export const FLOAT_MIN_H = 80
export const FLOAT_MAX_W = 600
export const FLOAT_MAX_H = 640

/** Минимальный размер области превью, который нельзя перекрывать доком. */
export const PREVIEW_MIN_W = 240
export const PREVIEW_MIN_H = 160
/** Padding контейнера превью (14px сверху/снизу и слева/справа). */
export const PREVIEW_CHROME_W = 28
/** Padding + две служебные полосы под превью (24 + 24 px). */
export const PREVIEW_CHROME_H = 28 + 48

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

function containsPoint(rect: ZoneRect, x: number, y: number): boolean {
  return (
    x >= rect.left && x <= rect.left + rect.width && y >= rect.top && y <= rect.top + rect.height
  )
}

function zoneScore(slot: DockSlot, rect: ZoneRect, x: number, y: number): number {
  if (slot === 'left') return (x - rect.left) / Math.max(1, rect.width)
  if (slot === 'right') return (rect.left + rect.width - x) / Math.max(1, rect.width)
  if (slot === 'top') return (y - rect.top) / Math.max(1, rect.height)
  if (slot === 'bottom') return (rect.top + rect.height - y) / Math.max(1, rect.height)
  return 0
}

export function detectDockZone(zones: DockZoneMap, x: number, y: number): DockSlot | null {
  const hits = (Object.keys(zones) as DockSlot[]).filter((slot) =>
    containsPoint(zones[slot], x, y),
  )
  if (hits.length === 0) return null
  if (hits.length === 1) return hits[0]
  const edgeHits = hits.filter((slot) => slot !== 'bottom-row')
  if (edgeHits.length === 0) return hits[0]
  edgeHits.sort((a, b) => zoneScore(a, zones[a], x, y) - zoneScore(b, zones[b], x, y))
  return edgeHits[0]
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

/**
 * Пересчитать точку захвата заголовка при откреплении из широкого слота
 * (top/bottom) в более узкое плавающее окно. Пропорционально масштабируем
 * позицию курсора и зажимаем внутрь [24, nextWidth - 24], чтобы окно не улетало.
 */
export function normalizeGrabX(grabX: number, sourceWidth: number, nextWidth: number): number {
  const width = Math.max(1, nextWidth)
  const scaled = sourceWidth > 0 ? (grabX * width) / sourceWidth : grabX
  const margin = Math.min(24, width / 2)
  return clamp(scaled, margin, width - margin)
}

export function maxSideWidth(mainRowWidth: number): number {
  const available = Math.floor(mainRowWidth - PREVIEW_MIN_W - PREVIEW_CHROME_W)
  return clamp(available, SIDE_MIN, SIDE_MAX)
}

export function maxStripHeight(workspaceHeight: number, bottomRowHeight: number): number {
  const available = Math.floor(workspaceHeight - bottomRowHeight - PREVIEW_MIN_H - PREVIEW_CHROME_H)
  return clamp(available, STRIP_MIN, STRIP_MAX)
}

export function clampBottomRowWidth(width: number): number {
  return clamp(Math.round(width), BOTTOM_ROW_MIN, BOTTOM_ROW_MAX)
}

export function resizeFloatingBox(
  start: Box,
  dx: number,
  dy: number,
  dir: ResizeDir,
  bounds: Size,
): Box {
  let top = start.top
  let left = start.left
  let width = start.width
  let height = start.height
  const right = start.left + start.width
  const bottom = start.top + start.height

  if (dir.h === 1) {
    const maxWidth = Math.max(
      FLOAT_MIN_W,
      Math.min(FLOAT_MAX_W, bounds.width - start.left, bounds.width),
    )
    width = clamp(Math.round(start.width + dx), FLOAT_MIN_W, maxWidth)
    left = start.left
  } else if (dir.h === -1) {
    const maxWidth = Math.max(
      FLOAT_MIN_W,
      Math.min(FLOAT_MAX_W, right, bounds.width),
    )
    width = clamp(Math.round(start.width - dx), FLOAT_MIN_W, maxWidth)
    left = right - width
    if (left < 0) {
      left = 0
      width = clamp(right, FLOAT_MIN_W, Math.min(FLOAT_MAX_W, bounds.width))
    }
  } else {
    left = clamp(start.left, 0, Math.max(0, bounds.width - width))
  }

  if (dir.v === 1) {
    const maxHeight = Math.max(
      FLOAT_MIN_H,
      Math.min(FLOAT_MAX_H, bounds.height - start.top, bounds.height),
    )
    height = clamp(Math.round(start.height + dy), FLOAT_MIN_H, maxHeight)
    top = start.top
  } else if (dir.v === -1) {
    const maxHeight = Math.max(
      FLOAT_MIN_H,
      Math.min(FLOAT_MAX_H, bottom, bounds.height),
    )
    height = clamp(Math.round(start.height - dy), FLOAT_MIN_H, maxHeight)
    top = bottom - height
    if (top < 0) {
      top = 0
      height = clamp(bottom, FLOAT_MIN_H, Math.min(FLOAT_MAX_H, bounds.height))
    }
  } else {
    top = clamp(start.top, 0, Math.max(0, bounds.height - height))
  }

  return { top, left, width, height }
}
