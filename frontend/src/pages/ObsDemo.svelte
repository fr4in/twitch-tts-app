<script lang="ts">
  import { onMount } from 'svelte'
  import {
    Bell,
    Camera,
    ChevronDown,
    ChevronUp,
    ExternalLink,
    Eye,
    EyeOff,
    Globe,
    Lock,
    Monitor,
    MoreVertical,
    Music,
    Plus,
    Settings,
    Trash2,
    Volume2,
    X,
  } from '@lucide/svelte'
  import {
    clamp,
    clampFloatingBox,
    detectZone,
    FLOAT_MAX_H,
    FLOAT_MAX_W,
    FLOAT_MIN_H,
    FLOAT_MIN_W,
    SIDE_MAX,
    SIDE_MIN,
    STRIP_MAX,
    STRIP_MIN,
    ZONE_SIDE,
    ZONE_STRIP,
    type Box,
    type DockSlot,
  } from '../lib/obsDemo'

  type Mode = 'attached' | 'floating'
  type InteractionKind = 'drag' | 'resize-side' | 'resize-strip' | 'resize-float'

  interface PointerSession {
    kind: InteractionKind
    pointerId: number
    startX: number
    startY: number
    grabX: number
    grabY: number
    width: number
    height: number
    startSize: number
    startBox: Box | null
  }

  const DOCK_FRAME_URL = `${import.meta.env.BASE_URL}dock.html`
  const HINT = 'Перетащите заголовок Twitch TTS, чтобы прикрепить к краю или открепить как окно'

  const scenes = ['Основная', 'Начало стрима', 'Общение', 'Пауза', 'Конец стрима']

  const sources = [
    { name: 'Вебкамера', icon: Camera, selected: true, hidden: false },
    { name: 'Захват игры', icon: Monitor, selected: false, hidden: false },
    { name: 'Оверлей TTS (Browser)', icon: Globe, selected: false, hidden: false },
    { name: 'Алерты', icon: Bell, selected: false, hidden: true },
    { name: 'Фоновая музыка', icon: Music, selected: false, hidden: false },
  ]

  const audioChannels = [
    { name: 'Устройство вывода', db: '-4.2 dB', level: 66, peak: 70, fader: 64 },
    { name: 'Микрофон/Aux', db: '-2.0 dB', level: 80, peak: 84, fader: 72 },
    { name: 'Браузер (TTS)', db: '0.0 dB', level: 92, peak: 95, fader: 80 },
  ]

  const controls = [
    'Начать трансляцию',
    'Начать запись',
    'Запустить виртуальную камеру',
    'Режим студии',
    'Настройки',
    'Выход',
  ]

  const audioScale = ['-60', '-50', '-40', '-30', '-20', '-10', '0']

  let mode = $state<Mode>('attached')
  let slot = $state<DockSlot>('right')
  let lastSlot = $state<DockSlot>('right')
  let sideWidth = $state(300)
  let stripHeight = $state(180)
  let floatBox = $state<Box>({ top: 110, left: 520, width: 320, height: 320 })

  let interaction = $state<InteractionKind | null>(null)
  let dragMoved = $state(false)
  let activeZone = $state<DockSlot | null>(null)
  let dragBox = $state<Box | null>(null)
  let layoutTick = $state(0)
  let dockRect = $state<Box>({ top: 52, left: 820, width: 300, height: 500 })

  let windowEl = $state<HTMLDivElement | null>(null)
  let workspaceEl = $state<HTMLDivElement | null>(null)
  let mainRowEl = $state<HTMLDivElement | null>(null)
  let bottomRowEl = $state<HTMLDivElement | null>(null)

  let session: PointerSession | null = null

  function slotBox(target: DockSlot): Box | null {
    if (!windowEl || !workspaceEl || !mainRowEl || !bottomRowEl) return null
    const win = windowEl.getBoundingClientRect()
    const ws = workspaceEl.getBoundingClientRect()
    const main = mainRowEl.getBoundingClientRect()
    const bottom = bottomRowEl.getBoundingClientRect()
    if (target === 'left' || target === 'right') {
      const width = clamp(sideWidth, SIDE_MIN, SIDE_MAX)
      return {
        top: main.top - win.top,
        left: (target === 'left' ? main.left : main.right - width) - win.left,
        width,
        height: main.height,
      }
    }
    const height = clamp(stripHeight, STRIP_MIN, STRIP_MAX)
    if (target === 'top') {
      return { top: ws.top - win.top, left: ws.left - win.left, width: ws.width, height }
    }
    return {
      top: bottom.top - win.top - height,
      left: ws.left - win.left,
      width: ws.width,
      height,
    }
  }

  function computeDockBox(): Box | null {
    if (interaction === 'drag' && dragMoved) {
      if (activeZone) return slotBox(activeZone)
      if (dragBox && windowEl) {
        const win = windowEl.getBoundingClientRect()
        return clampFloatingBox(dragBox, { width: win.width, height: win.height })
      }
    }
    if (mode === 'floating') {
      if (!windowEl) return null
      const win = windowEl.getBoundingClientRect()
      return clampFloatingBox(floatBox, { width: win.width, height: win.height })
    }
    return slotBox(slot)
  }

  function refreshDockBox(): void {
    const next = computeDockBox()
    if (!next) return
    if (
      Math.abs(next.top - dockRect.top) > 0.5 ||
      Math.abs(next.left - dockRect.left) > 0.5 ||
      Math.abs(next.width - dockRect.width) > 0.5 ||
      Math.abs(next.height - dockRect.height) > 0.5
    ) {
      dockRect = next
    }
  }

  $effect(() => {
    void mode
    void slot
    void sideWidth
    void stripHeight
    void floatBox
    void interaction
    void dragMoved
    void activeZone
    void dragBox
    void layoutTick
    refreshDockBox()
  })

  onMount(() => {
    layoutTick += 1
    const bump = () => {
      layoutTick += 1
    }
    const observer =
      typeof ResizeObserver !== 'undefined' ? new ResizeObserver(() => bump()) : null
    if (observer) {
      for (const el of [windowEl, workspaceEl, mainRowEl, bottomRowEl]) {
        if (el) observer.observe(el)
      }
    }
    window.addEventListener('resize', bump)
    return () => {
      observer?.disconnect()
      window.removeEventListener('resize', bump)
    }
  })

  function attach(zone: DockSlot): void {
    mode = 'attached'
    slot = zone
    lastSlot = zone
  }

  function detachToFloat(): void {
    if (!windowEl) return
    const win = windowEl.getBoundingClientRect()
    mode = 'floating'
    floatBox = clampFloatingBox(
      {
        top: dockRect.top,
        left: dockRect.left,
        width: dockRect.width,
        height: dockRect.height,
      },
      { width: win.width, height: win.height },
    )
  }

  function toggleFloat(): void {
    if (interaction) return
    if (mode === 'floating') attach(lastSlot)
    else detachToFloat()
  }

  function onTitlePointerDown(event: PointerEvent): void {
    if (event.button !== 0 || !windowEl) return
    const win = windowEl.getBoundingClientRect()
    const target = event.currentTarget as HTMLElement
    target.setPointerCapture?.(event.pointerId)
    const localX = event.clientX - win.left
    const localY = event.clientY - win.top
    session = {
      kind: 'drag',
      pointerId: event.pointerId,
      startX: event.clientX,
      startY: event.clientY,
      grabX: localX - dockRect.left,
      grabY: localY - dockRect.top,
      width: clamp(dockRect.width, FLOAT_MIN_W, FLOAT_MAX_W),
      height: clamp(dockRect.height, FLOAT_MIN_H, FLOAT_MAX_H),
      startSize: 0,
      startBox: null,
    }
    interaction = 'drag'
    dragMoved = false
    activeZone = null
    dragBox = null
  }

  function onTitlePointerMove(event: PointerEvent): void {
    if (!session || session.kind !== 'drag' || session.pointerId !== event.pointerId) return
    if (!dragMoved) {
      if (Math.hypot(event.clientX - session.startX, event.clientY - session.startY) < 4) return
      dragMoved = true
    }
    if (!windowEl || !workspaceEl) return
    const win = windowEl.getBoundingClientRect()
    const ws = workspaceEl.getBoundingClientRect()
    const zone = detectZone(
      { left: ws.left, top: ws.top, width: ws.width, height: ws.height },
      event.clientX,
      event.clientY,
    )
    activeZone = zone
    if (zone) {
      dragBox = null
      return
    }
    dragBox = {
      top: event.clientY - win.top - session.grabY,
      left: event.clientX - win.left - session.grabX,
      width: session.width,
      height: session.height,
    }
  }

  function finishPointer(event: PointerEvent): void {
    if (!session || session.pointerId !== event.pointerId) return
    const current = session
    const el = event.currentTarget as HTMLElement | null
    if (el?.hasPointerCapture?.(current.pointerId)) {
      el.releasePointerCapture(current.pointerId)
    }
    if (current.kind === 'drag' && dragMoved) {
      if (windowEl) {
        const win = windowEl.getBoundingClientRect()
        const bounds = { width: win.width, height: win.height }
        if (activeZone) {
          attach(activeZone)
        } else if (dragBox) {
          mode = 'floating'
          floatBox = clampFloatingBox(dragBox, bounds)
        }
      }
    }
    session = null
    interaction = null
    dragMoved = false
    activeZone = null
    dragBox = null
  }

  function onSplitterPointerDown(event: PointerEvent): void {
    if (event.button !== 0) return
    const target = event.currentTarget as HTMLElement
    target.setPointerCapture?.(event.pointerId)
    const side = slot === 'left' || slot === 'right'
    session = {
      kind: side ? 'resize-side' : 'resize-strip',
      pointerId: event.pointerId,
      startX: event.clientX,
      startY: event.clientY,
      grabX: 0,
      grabY: 0,
      width: 0,
      height: 0,
      startSize: side ? sideWidth : stripHeight,
      startBox: null,
    }
    interaction = side ? 'resize-side' : 'resize-strip'
    event.preventDefault()
    event.stopPropagation()
  }

  function onFloatHandlePointerDown(event: PointerEvent): void {
    if (event.button !== 0) return
    const target = event.currentTarget as HTMLElement
    target.setPointerCapture?.(event.pointerId)
    session = {
      kind: 'resize-float',
      pointerId: event.pointerId,
      startX: event.clientX,
      startY: event.clientY,
      grabX: 0,
      grabY: 0,
      width: 0,
      height: 0,
      startSize: 0,
      startBox: { ...floatBox },
    }
    interaction = 'resize-float'
    event.preventDefault()
    event.stopPropagation()
  }

  function onResizePointerMove(event: PointerEvent): void {
    if (!session || session.pointerId !== event.pointerId) return
    if (session.kind === 'resize-side') {
      const dx = event.clientX - session.startX
      const next = slot === 'left' ? session.startSize + dx : session.startSize - dx
      sideWidth = clamp(Math.round(next), SIDE_MIN, SIDE_MAX)
    } else if (session.kind === 'resize-strip') {
      const dy = event.clientY - session.startY
      const next = slot === 'top' ? session.startSize + dy : session.startSize - dy
      stripHeight = clamp(Math.round(next), STRIP_MIN, STRIP_MAX)
    } else if (session.kind === 'resize-float' && session.startBox && windowEl) {
      const win = windowEl.getBoundingClientRect()
      const box = session.startBox
      const dx = event.clientX - session.startX
      const dy = event.clientY - session.startY
      const maxWidth = Math.min(FLOAT_MAX_W, Math.max(FLOAT_MIN_W, win.width - box.left))
      const maxHeight = Math.min(FLOAT_MAX_H, Math.max(FLOAT_MIN_H, win.height - box.top))
      floatBox = {
        top: box.top,
        left: box.left,
        width: clamp(Math.round(box.width + dx), FLOAT_MIN_W, maxWidth),
        height: clamp(Math.round(box.height + dy), FLOAT_MIN_H, maxHeight),
      }
    }
  }

  const splitterOrientation = $derived(
    slot === 'left' || slot === 'right' ? 'vertical' : 'horizontal',
  )
</script>

<div class="obs-window" bind:this={windowEl}>
  <div class="obs-titlebar">OBS 31.1.2 — Профиль: Стрим — Сцена: Основная</div>
  <div class="obs-menubar" aria-hidden="true">
    {#each ['Файл', 'Правка', 'Вид', 'Док-панели', 'Профиль', 'Коллекция сцен', 'Инструменты', 'Справка'] as item}
      <span>{item}</span>
    {/each}
  </div>

  <div class="workspace" bind:this={workspaceEl}>
    {#if mode === 'attached' && slot === 'top' && !(interaction === 'drag' && dragMoved)}
      <div class="dock-placeholder slot-top" style={`height:${stripHeight}px`}></div>
    {/if}

    <div class="main-row" bind:this={mainRowEl}>
      {#if mode === 'attached' && slot === 'left' && !(interaction === 'drag' && dragMoved)}
        <div class="dock-placeholder slot-left" style={`width:${sideWidth}px`}></div>
      {/if}

      <div class="left-docks">
        <section class="obs-panel scenes-panel">
          <div class="panel-title">
            <span>Сцены</span>
            <span class="panel-title-icons" aria-hidden="true">
              <ExternalLink size={11} />
              <X size={12} />
            </span>
          </div>
          <ul class="obs-list scenes-list">
            {#each scenes as scene, index}
              <li class={{ selected: index === 0 }}>{scene}</li>
            {/each}
          </ul>
          <div class="panel-toolbar" aria-hidden="true">
            <Plus size={13} />
            <Trash2 size={12} />
            <span class="toolbar-sep"></span>
            <ChevronUp size={13} />
            <ChevronDown size={13} />
          </div>
        </section>

        <section class="obs-panel sources-panel">
          <div class="panel-title">
            <span>Источники</span>
            <span class="panel-title-icons" aria-hidden="true">
              <ExternalLink size={11} />
              <X size={12} />
            </span>
          </div>
          <ul class="obs-list sources-list">
            {#each sources as source}
              <li class={{ selected: source.selected, dimmed: source.hidden }}>
                <span class="source-kind" aria-hidden="true"><source.icon size={13} /></span>
                <span class="source-name">{source.name}</span>
                <span class="source-flags" aria-hidden="true">
                  {#if source.hidden}
                    <EyeOff size={12} />
                  {:else}
                    <Eye size={12} />
                  {/if}
                  <Lock size={11} />
                </span>
              </li>
            {/each}
          </ul>
          <div class="panel-toolbar" aria-hidden="true">
            <Plus size={13} />
            <Trash2 size={12} />
            <Settings size={12} />
            <span class="toolbar-sep"></span>
            <ChevronUp size={13} />
            <ChevronDown size={13} />
          </div>
        </section>
      </div>

      <div class="center-stage">
        <div class="preview-wrap">
          <div class="preview-canvas">
            <svg class="scene-art" viewBox="0 0 640 360" preserveAspectRatio="xMidYMid slice" aria-hidden="true">
              <defs>
                <linearGradient id="obs-sky" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="0" stop-color="#080e20" />
                  <stop offset="0.5" stop-color="#1a2450" />
                  <stop offset="1" stop-color="#3c2858" />
                </linearGradient>
                <linearGradient id="obs-ground" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="0" stop-color="#19172b" />
                  <stop offset="1" stop-color="#0c0c15" />
                </linearGradient>
                <linearGradient id="obs-crystal" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="0" stop-color="#b8f6ff" />
                  <stop offset="0.55" stop-color="#5fc7ff" />
                  <stop offset="1" stop-color="#7c5cff" />
                </linearGradient>
                <linearGradient id="obs-path" x1="0" y1="0" x2="1" y2="1">
                  <stop offset="0" stop-color="#2b2c48" />
                  <stop offset="1" stop-color="#141522" />
                </linearGradient>
                <radialGradient id="obs-glow" cx="0.5" cy="0.5" r="0.5">
                  <stop offset="0" stop-color="#7de3ff" stop-opacity="0.65" />
                  <stop offset="0.5" stop-color="#7c5cff" stop-opacity="0.22" />
                  <stop offset="1" stop-color="#7c5cff" stop-opacity="0" />
                </radialGradient>
                <radialGradient id="obs-moon" cx="0.38" cy="0.35" r="0.7">
                  <stop offset="0" stop-color="#f2e9ff" />
                  <stop offset="0.65" stop-color="#b9a5e8" />
                  <stop offset="1" stop-color="#6d5aa8" />
                </radialGradient>
              </defs>
              <rect width="640" height="360" fill="url(#obs-sky)" />
              <g fill="#cfe2ff">
                <circle cx="58" cy="42" r="1.2" opacity="0.8" />
                <circle cx="112" cy="72" r="1" opacity="0.55" />
                <circle cx="210" cy="36" r="1.4" opacity="0.7" />
                <circle cx="318" cy="58" r="0.9" opacity="0.5" />
                <circle cx="412" cy="28" r="1.1" opacity="0.65" />
                <circle cx="548" cy="62" r="1.3" opacity="0.7" />
                <circle cx="590" cy="26" r="0.9" opacity="0.5" />
                <circle cx="164" cy="110" r="0.8" opacity="0.45" />
              </g>
              <circle cx="486" cy="88" r="58" fill="url(#obs-glow)" opacity="0.5" />
              <circle cx="486" cy="88" r="36" fill="url(#obs-moon)" />
              <circle cx="474" cy="78" r="7" fill="#8b76bf" opacity="0.45" />
              <circle cx="499" cy="98" r="5" fill="#8b76bf" opacity="0.4" />
              <path d="M0 230 L74 150 L132 196 L210 118 L282 190 L338 152 L408 214 L470 168 L548 212 L640 154 L640 360 L0 360 Z" fill="#171a38" />
              <path d="M0 256 L88 204 L146 228 L226 172 L298 226 L374 196 L438 238 L512 202 L590 236 L640 212 L640 360 L0 360 Z" fill="#14152c" />
              <g fill="#0f1022">
                <rect x="46" y="214" width="18" height="52" />
                <rect x="54" y="204" width="4" height="12" />
                <rect x="74" y="230" width="24" height="36" />
                <rect x="84" y="220" width="4" height="12" />
                <rect x="530" y="224" width="20" height="46" />
                <rect x="558" y="236" width="14" height="34" />
                <rect x="566" y="226" width="3" height="12" />
              </g>
              <g fill="#ffcf7a" opacity="0.7">
                <rect x="52" y="226" width="3" height="4" />
                <rect x="60" y="238" width="3" height="4" />
                <rect x="82" y="240" width="3" height="4" />
                <rect x="538" y="234" width="3" height="4" />
                <rect x="564" y="244" width="3" height="4" />
              </g>
              <circle cx="320" cy="206" r="108" fill="url(#obs-glow)" opacity="0.65" />
              <path d="M304 238 L320 150 L336 238 L320 252 Z" fill="url(#obs-crystal)" />
              <path d="M320 150 L326 214 L320 252 L314 214 Z" fill="#e8fbff" opacity="0.55" />
              <path d="M286 242 L320 218 L354 242 L334 250 L306 250 Z" fill="#11122a" />
              <path d="M232 360 L300 262 L340 262 L430 360 Z" fill="url(#obs-path)" />
              <path d="M300 262 L340 262 L430 360 L388 360 Z" fill="#1e2038" opacity="0.8" />
              <g>
                <ellipse cx="286" cy="318" rx="26" ry="7" fill="#070912" opacity="0.65" />
                <path d="M276 318 L279 284 L292 280 L299 290 L296 318 Z" fill="#0b0d18" />
                <circle cx="288" cy="275" r="6.5" fill="#111524" />
                <path d="M282 276 Q288 270 294 276 L295 281 L281 281 Z" fill="#1d2440" />
                <rect x="299" y="286" width="4" height="20" rx="1.5" fill="#5fc7ff" opacity="0.8" />
              </g>
              <g fill="#8fe6ff" opacity="0.75">
                <rect x="250" y="236" width="3" height="3" />
                <rect x="392" y="222" width="3" height="3" />
                <rect x="368" y="252" width="2" height="2" />
                <rect x="268" y="206" width="2" height="2" />
              </g>
            </svg>

            <div class="hud hud-left" aria-hidden="true">
              <div class="hud-name">HP 100</div>
              <div class="hud-bar hp"><span></span></div>
              <div class="hud-bar mana"><span></span></div>
            </div>
            <div class="hud hud-right" aria-hidden="true">
              <span class="hud-chip"></span>
              <span class="hud-chip alt"></span>
              <span class="hud-chip"></span>
            </div>
            <div class="hud-abilities" aria-hidden="true">
              <span></span>
              <span></span>
              <span></span>
              <span></span>
            </div>

            <div class="webcam-source">
              <span class="webcam-label">Вебкамера</span>
              <div class="webcam-feed">
                <svg viewBox="0 0 120 90" preserveAspectRatio="xMidYMid slice" aria-hidden="true">
                  <defs>
                    <linearGradient id="obs-room" x1="0" y1="0" x2="0" y2="1">
                      <stop offset="0" stop-color="#2c3142" />
                      <stop offset="1" stop-color="#171a24" />
                    </linearGradient>
                  </defs>
                  <rect width="120" height="90" fill="url(#obs-room)" />
                  <rect x="8" y="10" width="22" height="28" fill="#3b4562" opacity="0.7" />
                  <rect x="86" y="16" width="26" height="8" rx="2" fill="#252a38" />
                  <rect x="80" y="56" width="36" height="34" rx="3" fill="#202431" />
                  <circle cx="60" cy="43" r="16" fill="#3d3440" />
                  <path d="M26 90 Q28 62 60 60 Q92 62 94 90 Z" fill="#374258" />
                  <path d="M44 58 Q60 68 76 58 L78 72 Q60 80 42 72 Z" fill="#4a6a8f" opacity="0.8" />
                </svg>
              </div>
              <span class="sel-handle tl" aria-hidden="true"></span>
              <span class="sel-handle tr" aria-hidden="true"></span>
              <span class="sel-handle bl" aria-hidden="true"></span>
              <span class="sel-handle br" aria-hidden="true"></span>
            </div>
          </div>
        </div>
        <div class="obs-hint">{HINT}</div>
      </div>

      {#if mode === 'attached' && slot === 'right' && !(interaction === 'drag' && dragMoved)}
        <div class="dock-placeholder slot-right" style={`width:${sideWidth}px`}></div>
      {/if}
    </div>

    {#if mode === 'attached' && slot === 'bottom' && !(interaction === 'drag' && dragMoved)}
      <div class="dock-placeholder slot-bottom" style={`height:${stripHeight}px`}></div>
    {/if}

    <div class="bottom-docks" bind:this={bottomRowEl}>
      <section class="obs-panel mixer-panel">
        <div class="panel-title">
          <span>Микшер аудио</span>
          <span class="panel-title-icons" aria-hidden="true">
            <ExternalLink size={11} />
            <X size={12} />
          </span>
        </div>
        <div class="mixer-body">
          {#each audioChannels as channel}
            <div class="audio-channel">
              <div class="channel-head">
                <span class="channel-name">{channel.name}</span>
                <span class="channel-db">{channel.db}</span>
              </div>
              <div class="vu-row">
                <div class="vu-meter">
                  <span class="vu-unfilled" style={`width:${100 - channel.level}%`}></span>
                  <span class="vu-peak" style={`left:${channel.peak}%`}></span>
                </div>
              </div>
              <div class="vu-scale" aria-hidden="true">
                {#each audioScale as mark}
                  <span>{mark}</span>
                {/each}
              </div>
              <div class="channel-controls" aria-hidden="true">
                <div class="fader-track">
                  <div class="fader-fill" style={`width:${channel.fader}%`}></div>
                  <span class="fader-thumb" style={`left:${channel.fader}%`}></span>
                </div>
                <Volume2 size={12} />
                <MoreVertical size={12} />
              </div>
            </div>
          {/each}
        </div>
      </section>

      <section class="obs-panel transitions-panel">
        <div class="panel-title">
          <span>Переходы между сценами</span>
          <span class="panel-title-icons" aria-hidden="true">
            <ExternalLink size={11} />
            <X size={12} />
          </span>
        </div>
        <div class="transitions-body">
          <div class="select-mock" aria-hidden="true">
            <span>Затухание</span>
            <ChevronDown size={12} />
          </div>
          <div class="field-label">Длительность</div>
          <div class="spin-mock" aria-hidden="true">
            <span>300 ms</span>
            <span class="spin-arrows">
              <ChevronUp size={10} />
              <ChevronDown size={10} />
            </span>
          </div>
        </div>
        <div class="panel-toolbar" aria-hidden="true">
          <Plus size={13} />
          <Trash2 size={12} />
          <Settings size={12} />
        </div>
      </section>

      <section class="obs-panel controls-panel">
        <div class="panel-title">
          <span>Управление</span>
          <span class="panel-title-icons" aria-hidden="true">
            <ExternalLink size={11} />
            <X size={12} />
          </span>
        </div>
        <div class="controls-body" aria-hidden="true">
          {#each controls as label}
            <div class="control-button">{label}</div>
          {/each}
        </div>
      </section>
    </div>

    {#if interaction === 'drag' && dragMoved}
      <div class="drop-zones" aria-hidden="true">
        <div
          class={{ 'drop-zone': true, 'zone-left': true, active: activeZone === 'left' }}
          style={`width:${ZONE_SIDE}px`}
        ></div>
        <div
          class={{ 'drop-zone': true, 'zone-right': true, active: activeZone === 'right' }}
          style={`width:${ZONE_SIDE}px`}
        ></div>
        <div
          class={{ 'drop-zone': true, 'zone-top': true, active: activeZone === 'top' }}
          style={`height:${ZONE_STRIP}px`}
        ></div>
        <div
          class={{ 'drop-zone': true, 'zone-bottom': true, active: activeZone === 'bottom' }}
          style={`height:${ZONE_STRIP}px`}
        ></div>
      </div>
    {/if}
  </div>

  <div class="statusbar">
    <span>LIVE: 00:00:00</span>
    <span>REC: 00:00:00</span>
    <span>CPU: 2.4%, 60.00 fps</span>
    <span class="network"><span class="net-dot" aria-hidden="true"></span>0 kb/s</span>
  </div>

  <div
    class={{
      'dock-shell': true,
      floating: mode === 'floating',
      dragging: interaction === 'drag' && dragMoved,
    }}
    data-mode={mode}
    data-slot={mode === 'attached' ? slot : 'floating'}
    style={`top:${dockRect.top}px;left:${dockRect.left}px;width:${dockRect.width}px;height:${dockRect.height}px`}
  >
    <div
      class="live-title"
      role="button"
      tabindex="0"
      aria-label="Twitch TTS — перетащить док-панель, двойной клик открепляет или возвращает в док"
      title="Перетащите, чтобы прикрепить к краю. Двойной клик — открепить или вернуть в док"
      onpointerdown={onTitlePointerDown}
      onpointermove={onTitlePointerMove}
      onpointerup={finishPointer}
      onpointercancel={finishPointer}
      ondblclick={toggleFloat}
    >
      <span class="live-title-text">Twitch TTS</span>
      <span class="live-title-note">{mode === 'floating' ? 'плавающее окно' : 'док OBS'}</span>
    </div>
    <div class="dock-frame-wrap">
      <iframe
        class="dock-frame"
        src={DOCK_FRAME_URL}
        title="Twitch TTS — док-панель"
        style={`pointer-events:${interaction ? 'none' : 'auto'}`}
      ></iframe>
    </div>

    {#if mode === 'attached'}
      <div
        class={`dock-splitter splitter-${slot}`}
        role="separator"
        aria-label="Изменить размер док-панели"
        aria-orientation={splitterOrientation}
        onpointerdown={onSplitterPointerDown}
        onpointermove={onResizePointerMove}
        onpointerup={finishPointer}
        onpointercancel={finishPointer}
      ></div>
    {:else}
      <div
        class="dock-resize-handle"
        role="separator"
        aria-label="Изменить размер плавающего окна"
        title="Изменить размер окна"
        onpointerdown={onFloatHandlePointerDown}
        onpointermove={onResizePointerMove}
        onpointerup={finishPointer}
        onpointercancel={finishPointer}
      ></div>
    {/if}
  </div>
</div>

<style>
  .obs-window {
    position: relative;
    display: flex;
    flex-direction: column;
    width: 100%;
    height: 100%;
    min-width: 0;
    min-height: 0;
    overflow: hidden;
    background: #1f2026;
    color: #d6d8de;
    font-family: 'Segoe UI', 'Segoe UI Variable Text', system-ui, sans-serif;
    font-size: 12px;
    line-height: 1.25;
    user-select: none;
    -webkit-font-smoothing: antialiased;
  }

  .obs-titlebar {
    display: flex;
    align-items: center;
    justify-content: center;
    flex: 0 0 26px;
    height: 26px;
    padding: 0 10px;
    background: #191a1f;
    border-bottom: 1px solid #14151a;
    color: #c9ccd4;
    font-size: 12px;
    letter-spacing: 0.01em;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }

  .obs-menubar {
    display: flex;
    align-items: center;
    flex: 0 0 24px;
    height: 24px;
    padding: 0 8px;
    gap: 2px;
    background: #1f2026;
    border-bottom: 1px solid #16171b;
    color: #c2c5ce;
    font-size: 11.5px;
    white-space: nowrap;
    overflow: hidden;
  }

  .obs-menubar span {
    padding: 2px 7px;
    border-radius: 2px;
  }

  .workspace {
    position: relative;
    display: flex;
    flex-direction: column;
    flex: 1 1 auto;
    min-width: 0;
    min-height: 0;
    overflow: hidden;
    background: #1f2026;
  }

  .main-row {
    display: flex;
    flex: 1 1 auto;
    min-width: 0;
    min-height: 0;
    overflow: hidden;
  }

  .dock-placeholder {
    flex: 0 0 auto;
    min-width: 0;
    min-height: 0;
    background: #1b1c22;
  }

  .dock-placeholder.slot-left,
  .dock-placeholder.slot-right {
    border-right: 1px solid #1d1e24;
    border-left: 1px solid #1d1e24;
  }

  .dock-placeholder.slot-top,
  .dock-placeholder.slot-bottom {
    border-top: 1px solid #1d1e24;
    border-bottom: 1px solid #1d1e24;
  }

  .left-docks {
    display: flex;
    flex-direction: column;
    flex: 0 0 196px;
    width: 196px;
    min-height: 0;
    border-right: 1px solid #1d1e24;
    background: #1f2026;
  }

  .obs-panel {
    display: flex;
    flex-direction: column;
    min-width: 0;
    min-height: 0;
    background: #1f2026;
    border-bottom: 1px solid #1d1e24;
  }

  .obs-panel:last-child {
    border-bottom: 0;
  }

  .scenes-panel {
    flex: 0 1 43%;
    min-height: 0;
  }

  .sources-panel {
    flex: 1 1 57%;
    min-height: 0;
  }

  .panel-title {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 6px;
    flex: 0 0 24px;
    height: 24px;
    padding: 0 5px 0 8px;
    background: #2e3038;
    border-bottom: 1px solid #1d1e24;
    color: #dcdee5;
    font-size: 11.5px;
    font-weight: 500;
    white-space: nowrap;
    overflow: hidden;
  }

  .panel-title > span:first-child {
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
  }

  .panel-title-icons {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    flex: 0 0 auto;
    color: #a9adb7;
  }

  .obs-list {
    flex: 1 1 auto;
    min-height: 0;
    margin: 0;
    padding: 2px 0;
    list-style: none;
    overflow: hidden;
  }

  .obs-list li {
    display: flex;
    align-items: center;
    height: 23px;
    padding: 0 8px;
    color: #d3d5db;
    font-size: 11.5px;
    white-space: nowrap;
  }

  .obs-list li.selected {
    background: #3c4a6b;
    color: #f1f4fb;
  }

  .scenes-list li {
    padding-left: 12px;
  }

  .sources-list li {
    gap: 6px;
  }

  .sources-list li.dimmed {
    opacity: 0.48;
  }

  .source-kind {
    display: inline-flex;
    align-items: center;
    flex: 0 0 auto;
    color: #9ea4b1;
  }

  .sources-list li.selected .source-kind {
    color: #d7e2fb;
  }

  .source-name {
    flex: 1 1 auto;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
  }

  .source-flags {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    flex: 0 0 auto;
    color: #a5a9b3;
  }

  .panel-toolbar {
    display: flex;
    align-items: center;
    gap: 8px;
    flex: 0 0 24px;
    height: 24px;
    padding: 0 8px;
    border-top: 1px solid #1d1e24;
    background: #23252b;
    color: #b7bac3;
  }

  .toolbar-sep {
    width: 1px;
    height: 13px;
    background: #3c3f45;
    margin: 0 1px;
  }

  .center-stage {
    position: relative;
    display: flex;
    flex-direction: column;
    flex: 1 1 auto;
    min-width: 0;
    min-height: 0;
    overflow: hidden;
    background: #17181d;
  }

  .preview-wrap {
    position: relative;
    display: flex;
    align-items: center;
    justify-content: center;
    flex: 1 1 auto;
    min-width: 0;
    min-height: 0;
    padding: 14px;
    overflow: hidden;
    background: #17181d;
    container-type: size;
  }

  .preview-canvas {
    position: relative;
    width: min(100cqw, calc(100cqh * 16 / 9));
    max-width: 100%;
    max-height: 100%;
    aspect-ratio: 16 / 9;
    overflow: hidden;
    border: 1px solid #101116;
    background: #0a1024;
    box-shadow: 0 5px 22px rgba(0, 0, 0, 0.42);
  }

  .scene-art {
    display: block;
    width: 100%;
    height: 100%;
  }

  .hud {
    position: absolute;
    display: flex;
    pointer-events: none;
  }

  .hud-left {
    top: 3.2%;
    left: 2.4%;
    flex-direction: column;
    gap: 3px;
    width: 25%;
  }

  .hud-name {
    font-size: 9px;
    font-weight: 600;
    letter-spacing: 0.08em;
    color: rgba(238, 244, 255, 0.86);
    text-shadow: 0 1px 2px rgba(0, 0, 0, 0.6);
  }

  .hud-bar {
    height: 5px;
    border: 1px solid rgba(10, 12, 20, 0.75);
    background: rgba(8, 10, 18, 0.65);
    overflow: hidden;
  }

  .hud-bar span {
    display: block;
    height: 100%;
  }

  .hud-bar.hp span {
    width: 82%;
    background: linear-gradient(90deg, #48d17c, #9be56b);
  }

  .hud-bar.mana span {
    width: 61%;
    background: linear-gradient(90deg, #4ea9ff, #8bd8ff);
  }

  .hud-right {
    top: 3.2%;
    right: 2.4%;
    gap: 4px;
  }

  .hud-chip {
    width: 14px;
    height: 14px;
    transform: rotate(45deg);
    border: 1px solid rgba(204, 224, 255, 0.5);
    background: rgba(18, 24, 44, 0.6);
  }

  .hud-chip.alt {
    background: rgba(95, 199, 255, 0.35);
  }

  .hud-abilities {
    position: absolute;
    left: 50%;
    bottom: 4%;
    display: flex;
    gap: 5px;
    transform: translateX(-50%);
  }

  .hud-abilities span {
    width: 22px;
    height: 22px;
    border: 1px solid rgba(188, 207, 255, 0.35);
    background: rgba(12, 16, 32, 0.62);
    box-shadow: inset 0 0 0 2px rgba(8, 10, 20, 0.45);
  }

  .hud-abilities span:nth-child(2) {
    border-color: rgba(124, 92, 255, 0.65);
    background: rgba(80, 68, 160, 0.45);
  }

  .webcam-source {
    position: absolute;
    right: 4.4%;
    bottom: 8%;
    width: 23%;
    aspect-ratio: 4 / 3;
    border: 2px solid #ff3b30;
    background: #141620;
    box-shadow: 0 4px 14px rgba(0, 0, 0, 0.45);
  }

  .webcam-label {
    position: absolute;
    left: -2px;
    bottom: calc(100% + 3px);
    padding: 1px 5px;
    background: rgba(16, 18, 26, 0.78);
    color: #e9edf7;
    font-size: 9.5px;
    line-height: 1.25;
    white-space: nowrap;
  }

  .webcam-feed {
    width: 100%;
    height: 100%;
    overflow: hidden;
  }

  .webcam-feed svg {
    display: block;
    width: 100%;
    height: 100%;
  }

  .sel-handle {
    position: absolute;
    width: 7px;
    height: 7px;
    background: #ff3b30;
    border: 1px solid #ffd6d3;
    box-sizing: border-box;
  }

  .sel-handle.tl {
    top: -4px;
    left: -4px;
  }

  .sel-handle.tr {
    top: -4px;
    right: -4px;
  }

  .sel-handle.bl {
    bottom: -4px;
    left: -4px;
  }

  .sel-handle.br {
    bottom: -4px;
    right: -4px;
  }

  .obs-hint {
    position: absolute;
    top: 6px;
    left: 50%;
    z-index: 15;
    max-width: calc(100% - 24px);
    padding: 3px 10px;
    transform: translateX(-50%);
    border: 1px solid rgba(60, 63, 69, 0.85);
    border-radius: 3px;
    background: rgba(20, 21, 26, 0.82);
    color: #aeb2bd;
    font-size: 11px;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
    pointer-events: none;
  }

  .bottom-docks {
    display: flex;
    flex: 0 0 224px;
    height: 224px;
    min-height: 0;
    border-top: 1px solid #1d1e24;
    background: #1f2026;
  }

  .mixer-panel {
    flex: 1 1 auto;
    border-right: 1px solid #1d1e24;
    border-bottom: 0;
  }

  .mixer-body {
    display: flex;
    flex-direction: column;
    gap: 4px;
    flex: 1 1 auto;
    min-height: 0;
    padding: 4px 9px 5px;
    overflow: hidden;
  }

  .audio-channel {
    display: flex;
    flex-direction: column;
    gap: 2px;
    min-height: 0;
    padding-bottom: 4px;
    border-bottom: 1px solid rgba(255, 255, 255, 0.05);
  }

  .audio-channel:last-child {
    border-bottom: 0;
    padding-bottom: 0;
  }

  .channel-head {
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    gap: 8px;
    height: 15px;
  }

  .channel-name {
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    color: #d7d9df;
    font-size: 11.5px;
  }

  .channel-db {
    flex: 0 0 auto;
    color: #aeb2bc;
    font-size: 10.5px;
    font-variant-numeric: tabular-nums;
  }

  .vu-row {
    display: flex;
    align-items: center;
  }

  .vu-meter {
    position: relative;
    width: 100%;
    height: 8px;
    border: 1px solid #17181d;
    background: linear-gradient(
      to right,
      #3fb950 0%,
      #3fb950 52%,
      #d6b23a 70%,
      #e5534b 86%,
      #e5534b 100%
    );
    overflow: hidden;
  }

  .vu-unfilled {
    position: absolute;
    top: 0;
    right: 0;
    bottom: 0;
    background: #15161b;
  }

  .vu-peak {
    position: absolute;
    top: 0;
    bottom: 0;
    width: 2px;
    margin-left: -1px;
    background: #f2f4f8;
    opacity: 0.85;
  }

  .vu-scale {
    display: flex;
    justify-content: space-between;
    color: #7f838e;
    font-size: 8.5px;
    line-height: 1;
    font-variant-numeric: tabular-nums;
  }

  .channel-controls {
    display: flex;
    align-items: center;
    gap: 7px;
    height: 15px;
    color: #aeb2bc;
  }

  .fader-track {
    position: relative;
    flex: 1 1 auto;
    height: 4px;
    margin-right: 2px;
    border-radius: 2px;
    background: #353841;
  }

  .fader-fill {
    height: 100%;
    border-radius: 2px;
    background: #2864b8;
  }

  .fader-thumb {
    position: absolute;
    top: 50%;
    width: 8px;
    height: 8px;
    transform: translate(-50%, -50%);
    border-radius: 50%;
    background: #6aa8ef;
    box-shadow: 0 0 0 1px #1d1e24;
  }

  .transitions-panel {
    flex: 0 0 196px;
    width: 196px;
    border-right: 1px solid #1d1e24;
    border-bottom: 0;
  }

  .transitions-panel .panel-title {
    font-size: 11px;
  }

  .transitions-body {
    display: flex;
    flex-direction: column;
    gap: 6px;
    flex: 1 1 auto;
    min-height: 0;
    padding: 8px;
  }

  .select-mock,
  .spin-mock {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 6px;
    height: 24px;
    padding: 0 6px 0 8px;
    border: 1px solid #15161b;
    border-radius: 2px;
    background: #353841;
    color: #e0e2e8;
    font-size: 11.5px;
    white-space: nowrap;
  }

  .field-label {
    color: #9fa3ae;
    font-size: 10.5px;
  }

  .spin-arrows {
    display: inline-flex;
    flex-direction: column;
    line-height: 0;
    color: #b8bcc6;
  }

  .controls-panel {
    flex: 0 0 198px;
    width: 198px;
    border-bottom: 0;
  }

  .controls-body {
    display: flex;
    flex-direction: column;
    gap: 4px;
    flex: 1 1 auto;
    min-height: 0;
    padding: 7px 8px;
    overflow: hidden;
  }

  .control-button {
    display: flex;
    align-items: center;
    justify-content: center;
    flex: 0 0 24px;
    height: 24px;
    border: 1px solid #1d1e24;
    border-radius: 2px;
    background: #353841;
    color: #e1e3e9;
    font-size: 11.5px;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }

  .statusbar {
    display: flex;
    align-items: center;
    justify-content: flex-end;
    gap: 14px;
    flex: 0 0 22px;
    height: 22px;
    padding: 0 10px;
    border-top: 1px solid #16171b;
    background: #1b1c22;
    color: #aeb2bc;
    font-size: 10.5px;
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
    overflow: hidden;
  }

  .network {
    display: inline-flex;
    align-items: center;
    gap: 5px;
  }

  .net-dot {
    width: 7px;
    height: 7px;
    border-radius: 50%;
    background: #3fb950;
    box-shadow: 0 0 4px rgba(63, 185, 80, 0.5);
  }

  .drop-zones {
    position: absolute;
    inset: 0;
    z-index: 80;
    pointer-events: none;
  }

  .drop-zone {
    position: absolute;
    box-sizing: border-box;
    border: 1px dashed rgba(59, 130, 246, 0.5);
    background: rgba(59, 130, 246, 0.06);
  }

  .drop-zone.active {
    border: 2px solid #3b82f6;
    background: rgba(59, 130, 246, 0.22);
  }

  .zone-left {
    top: 0;
    bottom: 0;
    left: 0;
  }

  .zone-right {
    top: 0;
    right: 0;
    bottom: 0;
  }

  .zone-top {
    top: 0;
    left: 0;
    right: 0;
  }

  .zone-bottom {
    right: 0;
    bottom: 0;
    left: 0;
  }

  .dock-shell {
    position: absolute;
    z-index: 50;
    display: flex;
    flex-direction: column;
    min-width: 0;
    min-height: 0;
    overflow: hidden;
    border: 1px solid #1d1e24;
    background: #1f2026;
  }

  .dock-shell.floating {
    z-index: 60;
    border-color: #3c3f45;
    box-shadow: 0 12px 34px rgba(0, 0, 0, 0.55);
  }

  .dock-shell.dragging {
    z-index: 70;
    box-shadow: 0 16px 38px rgba(0, 0, 0, 0.55);
  }

  .live-title {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    flex: 0 0 24px;
    height: 24px;
    padding: 0 6px 0 8px;
    background: #2e3038;
    border-bottom: 1px solid #1d1e24;
    color: #e2e4ea;
    font-size: 11.5px;
    font-weight: 500;
    white-space: nowrap;
    cursor: grab;
    touch-action: none;
  }

  .dock-shell.dragging .live-title {
    cursor: grabbing;
  }

  .live-title-text {
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
  }

  .live-title-note {
    flex: 0 0 auto;
    color: #8f94a1;
    font-size: 10px;
    font-weight: 400;
  }

  .dock-frame-wrap {
    position: relative;
    flex: 1 1 auto;
    min-height: 0;
    min-width: 0;
    overflow: hidden;
    background: #0e0e10;
  }

  .dock-frame {
    display: block;
    width: 100%;
    height: 100%;
    border: 0;
    background: #0e0e10;
  }

  .dock-splitter {
    position: absolute;
    z-index: 2;
    background: transparent;
    touch-action: none;
  }

  .dock-splitter:hover,
  .dock-splitter:active {
    background: rgba(59, 130, 246, 0.55);
  }

  .splitter-left,
  .splitter-right {
    top: 0;
    bottom: 0;
    width: 5px;
    cursor: col-resize;
  }

  .splitter-left {
    right: 0;
  }

  .splitter-right {
    left: 0;
  }

  .splitter-top,
  .splitter-bottom {
    right: 0;
    left: 0;
    height: 5px;
    cursor: row-resize;
  }

  .splitter-top {
    bottom: 0;
  }

  .splitter-bottom {
    top: 0;
  }

  .dock-resize-handle {
    position: absolute;
    right: 0;
    bottom: 0;
    z-index: 4;
    width: 16px;
    height: 16px;
    cursor: nwse-resize;
    touch-action: none;
    background: linear-gradient(
      135deg,
      transparent 0 46%,
      rgba(190, 197, 214, 0.55) 46% 53%,
      transparent 53% 66%,
      rgba(190, 197, 214, 0.55) 66% 73%,
      transparent 73%
    );
  }
</style>
