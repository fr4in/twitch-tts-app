import { describe, expect, it } from 'vitest'
import {
  BOTTOM_ROW_MAX,
  BOTTOM_ROW_MIN,
  clampBottomRowWidth,
  clampFloatingBox,
  detectDockZone,
  detectZone,
  FLOAT_MAX_H,
  FLOAT_MAX_W,
  FLOAT_MIN_H,
  FLOAT_MIN_W,
  maxSideWidth,
  maxStripHeight,
  normalizeGrabX,
  resizeFloatingBox,
  SIDE_MAX,
  SIDE_MIN,
  STRIP_MIN,
  type DockZoneMap,
} from './obsDemo'

const workspace = { left: 0, top: 52, width: 1200, height: 700 }

const zoneMap: DockZoneMap = {
  left: { left: 0, top: 52, width: 180, height: 460 },
  right: { left: 1020, top: 52, width: 180, height: 460 },
  top: { left: 0, top: 52, width: 1200, height: 100 },
  bottom: { left: 0, top: 412, width: 1200, height: 100 },
  'bottom-row': { left: 880, top: 512, width: 320, height: 240 },
}

describe('obs demo drag helpers', () => {
  it('detects edge zones and floating outside them', () => {
    expect(detectZone(workspace, 40, 400)).toBe('left')
    expect(detectZone(workspace, 1160, 400)).toBe('right')
    expect(detectZone(workspace, 600, 70)).toBe('top')
    expect(detectZone(workspace, 600, 720)).toBe('bottom')
    expect(detectZone(workspace, 600, 350)).toBeNull()
    expect(detectZone(workspace, 40, 20)).toBeNull()
  })

  it('prefers the nearest edge in corners', () => {
    expect(detectZone(workspace, 8, 54)).toBe('top')
    expect(detectZone(workspace, 30, 130)).toBe('left')
    expect(detectZone(workspace, 1180, 752)).toBe('bottom')
  })

  it('detects all five zones including bottom-row', () => {
    expect(detectDockZone(zoneMap, 40, 200)).toBe('left')
    expect(detectDockZone(zoneMap, 1160, 200)).toBe('right')
    expect(detectDockZone(zoneMap, 600, 70)).toBe('top')
    expect(detectDockZone(zoneMap, 600, 480)).toBe('bottom')
    expect(detectDockZone(zoneMap, 1000, 600)).toBe('bottom-row')
    expect(detectDockZone(zoneMap, 500, 300)).toBeNull()
    expect(detectDockZone(zoneMap, 400, 600)).toBeNull()
  })

  it('clamps floating window size and keeps it inside the OBS window', () => {
    expect(clampFloatingBox({ top: -50, left: -20, width: 100, height: 40 }, workspace)).toEqual({
      top: 0,
      left: 0,
      width: FLOAT_MIN_W,
      height: FLOAT_MIN_H,
    })
    expect(
      clampFloatingBox({ top: 9999, left: 9999, width: 999, height: 999 }, workspace),
    ).toEqual({
      top: workspace.height - FLOAT_MAX_H,
      left: workspace.width - FLOAT_MAX_W,
      width: FLOAT_MAX_W,
      height: FLOAT_MAX_H,
    })
  })

  it('normalizes grabX when leaving wide top/bottom slots', () => {
    expect(normalizeGrabX(720, 1440, 600)).toBe(300)
    expect(normalizeGrabX(1430, 1440, 600)).toBe(576)
    expect(normalizeGrabX(5, 1440, 600)).toBe(24)
    expect(normalizeGrabX(150, 316, 316)).toBe(150)
    expect(normalizeGrabX(10, 300, 240)).toBe(24)
    expect(normalizeGrabX(290, 300, 240)).toBe(216)
  })

  it('limits side and strip sizes with dynamic preview bounds', () => {
    expect(maxSideWidth(1440)).toBe(SIDE_MAX)
    expect(maxSideWidth(600)).toBe(332)
    expect(maxSideWidth(300)).toBe(SIDE_MIN)
    expect(maxStripHeight(900, 240)).toBe(424)
    expect(maxStripHeight(700, 240)).toBe(224)
    expect(maxStripHeight(400, 240)).toBe(STRIP_MIN)
    expect(maxStripHeight(2000, 240)).toBe(460)
  })

  it('clamps bottom-row width to 240..520', () => {
    expect(clampBottomRowWidth(100)).toBe(BOTTOM_ROW_MIN)
    expect(clampBottomRowWidth(320)).toBe(320)
    expect(clampBottomRowWidth(900)).toBe(BOTTOM_ROW_MAX)
  })

  it('resizes floating window from edges and corners', () => {
    const start = { top: 100, left: 200, width: 300, height: 200 }
    const bounds = { width: 1200, height: 800 }
    expect(resizeFloatingBox(start, 100, 0, { h: 1, v: 0 }, bounds)).toEqual({
      top: 100,
      left: 200,
      width: 400,
      height: 200,
    })
    expect(resizeFloatingBox(start, -100, 0, { h: -1, v: 0 }, bounds)).toEqual({
      top: 100,
      left: 100,
      width: 400,
      height: 200,
    })
    expect(resizeFloatingBox(start, 0, 50, { h: 0, v: 1 }, bounds)).toEqual({
      top: 100,
      left: 200,
      width: 300,
      height: 250,
    })
    expect(resizeFloatingBox(start, 0, -50, { h: 0, v: -1 }, bounds)).toEqual({
      top: 50,
      left: 200,
      width: 300,
      height: 250,
    })
    expect(resizeFloatingBox(start, -50, -50, { h: -1, v: -1 }, bounds)).toEqual({
      top: 50,
      left: 150,
      width: 350,
      height: 250,
    })
    // min/max and bounds clamping
    expect(resizeFloatingBox(start, -1000, 0, { h: 1, v: 0 }, bounds).width).toBe(FLOAT_MIN_W)
    expect(resizeFloatingBox(start, 1000, 0, { h: 1, v: 0 }, bounds).width).toBe(FLOAT_MAX_W)
    expect(resizeFloatingBox(start, 1000, 0, { h: -1, v: 0 }, bounds)).toEqual({
      top: 100,
      left: 260,
      width: FLOAT_MIN_W,
      height: 200,
    })
    const nearRight = { top: 100, left: 900, width: 200, height: 200 }
    expect(resizeFloatingBox(nearRight, 500, 0, { h: 1, v: 0 }, bounds).width).toBe(300)
    expect(resizeFloatingBox(start, 0, 1000, { h: 0, v: 1 }, bounds).height).toBe(FLOAT_MAX_H)
    expect(resizeFloatingBox(start, 0, -1000, { h: 0, v: 1 }, bounds).height).toBe(FLOAT_MIN_H)
  })
})
