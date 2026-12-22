import { describe, expect, it } from 'vitest'
import { HOTKEY_MODIFIER_HINT, hotkeyValidationError, isAllowedHotkey } from './hotkeys'

describe('hotkeys', () => {
  it('allows empty values and modifiers', () => {
    expect(isAllowedHotkey('')).toBe(true)
    expect(isAllowedHotkey('ctrl+alt+k')).toBe(true)
    expect(isAllowedHotkey('ctrl++')).toBe(true)
    expect(isAllowedHotkey('shift+a')).toBe(true)
  })

  it('allows only function keys and numpad keys without modifiers', () => {
    for (const value of ['f1', 'f9', 'F24', 'kp_0', 'kp_5', 'num3']) {
      expect(isAllowedHotkey(value), value).toBe(true)
    }
    expect(isAllowedHotkey('f25')).toBe(false)
  })

  it('rejects bare printable keys', () => {
    for (const value of ['a', 'space', 'enter', '5', 'left']) {
      expect(isAllowedHotkey(value), value).toBe(false)
    }
  })

  it('returns a readable validation error for disallowed keys', () => {
    expect(hotkeyValidationError('')).toBeNull()
    expect(hotkeyValidationError('ctrl+k')).toBeNull()
    expect(hotkeyValidationError('a')).toBe(HOTKEY_MODIFIER_HINT)
    expect(hotkeyValidationError('space')).toBe(HOTKEY_MODIFIER_HINT)
  })
})
