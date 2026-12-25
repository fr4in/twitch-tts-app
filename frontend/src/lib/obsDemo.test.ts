import { describe, expect, it } from 'vitest'
import {
  clampFloatingBox,
  detectZone,
  FLOAT_MAX_H,
  FLOAT_MAX_W,
  FLOAT_MIN_H,
  FLOAT_MIN_W,
} from './obsDemo'

const workspace = { left: 0, top: 52, width: 1200, height: 700 }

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
})
