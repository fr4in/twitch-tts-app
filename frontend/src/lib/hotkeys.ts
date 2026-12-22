export const HOTKEY_MODIFIER_HINT =
  'Одиночная клавиша без модификатора запрещена — используйте Ctrl/Alt/Shift/Win, F1–F24 или NumPad'

export function isAllowedHotkey(value: string): boolean {
  const text = value.trim().toLowerCase()
  if (!text) return true
  if (text.endsWith('++')) return true
  const parts = text.split('+').filter(Boolean)
  if (parts.length < 2) {
    const key = parts[0] || ''
    return (
      /^f([1-9]|1[0-9]|2[0-4])$/.test(key) ||
      /^kp_[0-9]$/.test(key) ||
      /^num[0-9]$/.test(key)
    )
  }
  return true
}

export function hotkeyValidationError(value: string): string | null {
  const text = value.trim()
  if (!text || isAllowedHotkey(text)) return null
  return HOTKEY_MODIFIER_HINT
}
