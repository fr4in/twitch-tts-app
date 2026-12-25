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
    LayoutGrid,
    Lock,
    Monitor,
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
  const PREVIEW_URL = `${import.meta.env.BASE_URL}obs-preview.jpg`
  const HINT = 'Перетащите заголовок Twitch TTS, чтобы прикрепить к краю или открепить как окно'
  const TITLE = 'OBS 33.0.3 - Профиль: Стрим - Сцена: Основная'

  const menuItems = [
    'Файл (F)',
    'Правка (E)',
    'Вид (V)',
    'Док-панели (D)',
    'Профиль (P)',
    'Коллекция сцен (S)',
    'Сервис (T)',
    'Справка (H)',
  ]

  const scenes = ['Основная', 'Начало стрима', 'Общение', 'Пауза', 'Конец стрима']

  const sources = [
    { name: 'Вебкамера', icon: Camera, selected: false, hidden: false },
    { name: 'Захват игры', icon: Monitor, selected: true, hidden: false },
    { name: 'Оверлей TTS (Browser)', icon: Globe, selected: false, hidden: false },
    { name: 'Алерты', icon: Bell, selected: false, hidden: true },
    { name: 'Фоновая музыка', icon: Music, selected: false, hidden: false },
  ]

  const audioChannels = [
    { name: 'Микр/доп', badge: 'Активен', db: '-2.0 dB', level: 74, peak: 81, knob: 0.12 },
    { name: 'Браузер', badge: 'Активен', db: '0.0 dB', level: 90, peak: 95, knob: 0 },
    { name: 'Устройство вывода', badge: 'Общий', db: '-4.2 dB', level: 66, peak: 73, knob: 0.24 },
  ]

  const dbScale = ['0', '-6', '-12', '-18', '-24', '-30', '-36', '-42', '-48', '-54', '-60']

  const controls = [
    { label: 'Начать трансляцию', gear: false },
    { label: 'Начать запись', gear: false },
    { label: 'Запуск виртуальной камеры', gear: true },
    { label: 'Режим студии', gear: false },
    { label: 'Настройки', gear: false },
  ]

  let mode = $state<Mode>('attached')
  let slot = $state<DockSlot>('right')
  let lastSlot = $state<DockSlot>('right')
  let sideWidth = $state(316)
  let stripHeight = $state(180)
  let floatBox = $state<Box>({ top: 110, left: 520, width: 320, height: 320 })

  let interaction = $state<InteractionKind | null>(null)
  let dragMoved = $state(false)
  let activeZone = $state<DockSlot | null>(null)
  let dragBox = $state<Box | null>(null)
  let layoutTick = $state(0)
  let dockRect = $state<Box>({ top: 50, left: 1124, width: 316, height: 500 })
  let previewAvailable = $state(true)

  let windowEl = $state<HTMLDivElement | null>(null)
  let workspaceEl = $state<HTMLDivElement | null>(null)
  let mainRowEl = $state<HTMLDivElement | null>(null)
  let bottomRowEl = $state<HTMLDivElement | null>(null)
  let iframeEl = $state<HTMLIFrameElement | null>(null)

  let session: PointerSession | null = null

  function injectDockDemoCss(): void {
    const doc = iframeEl?.contentDocument
    if (!doc || !doc.head || doc.querySelector('style[data-obs-demo-fix]')) return
    const style = doc.createElement('style')
    style.setAttribute('data-obs-demo-fix', '')
    style.textContent = '.dock .job-nick { flex-shrink: 0; }'
    doc.head.appendChild(style)
  }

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
    const injectTimer = window.setTimeout(injectDockDemoCss, 350)
    return () => {
      observer?.disconnect()
      window.removeEventListener('resize', bump)
      window.clearTimeout(injectTimer)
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
  <div class="obs-titlebar">{TITLE}</div>
  <div class="obs-menubar" aria-hidden="true">
    {#each menuItems as item}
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

      <div class="center-stage">
        <div class="preview-wrap">
          <div class="preview-canvas">
            <div class="preview-image">
              {#if previewAvailable}
                <img
                  src={PREVIEW_URL}
                  alt=""
                  draggable="false"
                  onerror={() => (previewAvailable = false)}
                />
              {/if}
            </div>
            <span class="sel-handle tl" aria-hidden="true"></span>
            <span class="sel-handle tr" aria-hidden="true"></span>
            <span class="sel-handle bl" aria-hidden="true"></span>
            <span class="sel-handle br" aria-hidden="true"></span>
            <span class="sel-handle mt" aria-hidden="true"></span>
            <span class="sel-handle mb" aria-hidden="true"></span>
            <span class="sel-handle ml" aria-hidden="true"></span>
            <span class="sel-handle mr" aria-hidden="true"></span>
          </div>
        </div>

        <div class="preview-zoom-bar" aria-hidden="true">
          <span class="zoom-controls">
            <span class="zoom-btn">-</span>
            <span class="zoom-value">100%</span>
            <span class="zoom-btn">+</span>
          </span>
          <span class="zoom-select">
            <span>По размеру окна</span>
            <ChevronDown size={11} />
          </span>
        </div>
        <div class="preview-source-bar" aria-hidden="true">
          <span class="source-bar-label">Захват игры</span>
          <span class="source-bar-actions">
            <span class="bar-btn">Свойства</span>
            <span class="bar-btn">Фильтры</span>
          </span>
        </div>
      </div>

      {#if mode === 'attached' && slot === 'right' && !(interaction === 'drag' && dragMoved)}
        <div class="dock-placeholder slot-right" style={`width:${sideWidth}px`}></div>
      {/if}
    </div>

    {#if mode === 'attached' && slot === 'bottom' && !(interaction === 'drag' && dragMoved)}
      <div class="dock-placeholder slot-bottom" style={`height:${stripHeight}px`}></div>
    {/if}

    <div class="bottom-docks" bind:this={bottomRowEl}>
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

      <section class="obs-panel mixer-panel">
        <div class="panel-title">
          <span>Микшер звука</span>
          <span class="panel-title-icons" aria-hidden="true">
            <ExternalLink size={11} />
            <X size={12} />
          </span>
        </div>
        <div class="mixer-channels">
          {#each audioChannels as channel}
            <div class="mixer-channel" style={`--knob:${channel.knob}`}>
              <div class="mixer-head">
                <span class={{ 'mixer-badge': true, master: channel.badge === 'Общий' }}>
                  {channel.badge}
                </span>
                <div class="mixer-name-row">
                  <span class="mixer-name">{channel.name}</span>
                  <span class="mixer-db">{channel.db}</span>
                </div>
              </div>
              <div class="mixer-meter-row">
                <div class="vu-v-meter" aria-hidden="true">
                  <span class="vu-v-unfilled" style={`height:${100 - channel.level}%`}></span>
                  <span class="vu-v-peak" style={`bottom:${channel.peak}%`}></span>
                </div>
                <div class="v-slider" aria-hidden="true">
                  <div class="v-track"></div>
                  <div class="v-fill"></div>
                  <span class="v-thumb"></span>
                </div>
                <div class="v-scale" aria-hidden="true">
                  {#each dbScale as mark}
                    <span>{mark}</span>
                  {/each}
                </div>
              </div>
              <div class="channel-footer" aria-hidden="true">
                <Volume2 size={12} />
                <X size={11} />
              </div>
            </div>
          {/each}
        </div>
        <div class="panel-toolbar mixer-toolbar" aria-hidden="true">
          <span class="mixer-hidden">Скрыто: 0</span>
          <span class="mixer-toolbar-actions">
            <LayoutGrid size={12} />
            <Settings size={12} />
            <span class="mixer-options">Опции <ChevronDown size={10} /></span>
          </span>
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
          {#each controls as control}
            {#if control.gear}
              <div class="control-row">
                <div class="control-button">{control.label}</div>
                <div class="control-gear"><Settings size={12} /></div>
              </div>
            {:else}
              <div class="control-button">{control.label}</div>
            {/if}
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
    <span class="status-hint" title={HINT}>{HINT}</span>
    <div class="status-right">
      <span class="signal-icon" aria-hidden="true">
        <i></i><i></i><i></i><i></i>
      </span>
      <span class="status-item">
        <span class="status-dot" aria-hidden="true"></span>00:00:00
      </span>
      <span class="status-item">
        <span class="status-dot" aria-hidden="true"></span>00:00:00
      </span>
      <span>CPU: 3.6%</span>
      <span>60.00 / 60.00 FPS</span>
    </div>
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
      role="group"
      aria-label="Заголовок док-панели Twitch TTS"
      title="Перетащите, чтобы прикрепить к краю. Двойной клик — открепить или вернуть в док"
      onpointerdown={onTitlePointerDown}
      onpointermove={onTitlePointerMove}
      onpointerup={finishPointer}
      onpointercancel={finishPointer}
      ondblclick={toggleFloat}
    >
      <span class="live-title-text">Twitch TTS</span>
      <span class="dock-title-actions">
        <button
          type="button"
          class="dock-title-icon dock-detach-btn"
          aria-label={mode === 'floating' ? 'Вернуть в док' : 'Открепить'}
          title={mode === 'floating' ? 'Вернуть в док' : 'Открепить'}
          onpointerdown={(event) => event.stopPropagation()}
          onclick={(event) => {
            event.stopPropagation()
            toggleFloat()
          }}
          ondblclick={(event) => event.stopPropagation()}
        >
          <ExternalLink size={11} />
        </button>
        <span class="dock-title-icon" aria-hidden="true"><X size={12} /></span>
      </span>
    </div>
    <div class="dock-frame-wrap">
      <iframe
        bind:this={iframeEl}
        class="dock-frame"
        src={DOCK_FRAME_URL}
        title="Twitch TTS — док-панель"
        onload={injectDockDemoCss}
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
    gap: 1px;
    background: #1f2026;
    border-bottom: 1px solid #16171b;
    color: #c2c5ce;
    font-size: 11.5px;
    white-space: nowrap;
    overflow: hidden;
  }

  .obs-menubar span {
    padding: 2px 6px;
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
    background: #000000;
    box-shadow:
      0 0 0 2px #ff3b30,
      0 5px 22px rgba(0, 0, 0, 0.45);
  }

  .preview-image {
    width: 100%;
    height: 100%;
    overflow: hidden;
    background: #000000;
  }

  .preview-image img {
    display: block;
    width: 100%;
    height: 100%;
    object-fit: cover;
    pointer-events: none;
  }

  .sel-handle {
    position: absolute;
    z-index: 3;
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
    right: -4px;
    bottom: -4px;
  }

  .sel-handle.mt {
    top: -4px;
    left: 50%;
    transform: translateX(-50%);
  }

  .sel-handle.mb {
    bottom: -4px;
    left: 50%;
    transform: translateX(-50%);
  }

  .sel-handle.ml {
    top: 50%;
    left: -4px;
    transform: translateY(-50%);
  }

  .sel-handle.mr {
    top: 50%;
    right: -4px;
    transform: translateY(-50%);
  }

  .preview-zoom-bar,
  .preview-source-bar {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    flex: 0 0 24px;
    height: 24px;
    padding: 0 10px;
    border-top: 1px solid #121318;
    background: #23242b;
    color: #b6bac4;
    font-size: 10.5px;
    white-space: nowrap;
    overflow: hidden;
  }

  .preview-source-bar {
    background: #1f2026;
  }

  .zoom-controls {
    display: inline-flex;
    align-items: center;
    gap: 12px;
    flex: 0 0 auto;
    font-variant-numeric: tabular-nums;
  }

  .zoom-btn {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 16px;
    height: 16px;
    border-radius: 2px;
    color: #aeb2bc;
    font-size: 13px;
    line-height: 1;
  }

  .zoom-value {
    min-width: 34px;
    text-align: center;
    color: #d5d8e0;
  }

  .zoom-select {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    flex: 0 1 auto;
    min-width: 0;
    height: 18px;
    padding: 0 6px 0 8px;
    border: 1px solid #15161b;
    border-radius: 2px;
    background: #2c2f38;
    color: #d5d8e0;
    font-size: 10.5px;
    overflow: hidden;
    text-overflow: ellipsis;
  }

  .source-bar-label {
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    color: #aeb2bc;
  }

  .source-bar-actions {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    flex: 0 0 auto;
  }

  .bar-btn {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    height: 18px;
    padding: 0 8px;
    border: 1px solid #15161b;
    border-radius: 2px;
    background: #2c2f38;
    color: #c7cad3;
    font-size: 10.5px;
  }

  .bottom-docks {
    display: flex;
    flex: 0 0 240px;
    height: 240px;
    min-width: 0;
    min-height: 0;
    border-top: 1px solid #1d1e24;
    background: #1f2026;
  }

  .obs-panel {
    display: flex;
    flex-direction: column;
    min-width: 0;
    min-height: 0;
    background: #1f2026;
    border-right: 1px solid #1d1e24;
  }

  .obs-panel:last-child {
    border-right: 0;
  }

  .scenes-panel {
    flex: 0 0 160px;
    width: 160px;
  }

  .sources-panel {
    flex: 0 0 206px;
    width: 206px;
  }

  .mixer-panel {
    flex: 1 1 auto;
    min-width: 0;
  }

  .transitions-panel {
    flex: 0 0 196px;
    width: 196px;
  }

  .controls-panel {
    flex: 0 0 242px;
    width: 242px;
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
    padding: 0;
    list-style: none;
    overflow: hidden;
  }

  .scenes-list {
    display: flex;
    flex-direction: column;
    gap: 3px;
    padding: 5px 6px;
  }

  .scenes-list li {
    display: flex;
    align-items: center;
    flex: 0 0 23px;
    height: 23px;
    padding: 0 9px;
    border-radius: 4px;
    background: #2c2f3a;
    color: #e0e3eb;
    font-size: 11px;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }

  .scenes-list li.selected {
    background: #2852c8;
    color: #ffffff;
  }

  .sources-list {
    padding: 2px 0;
  }

  .sources-list li {
    display: flex;
    align-items: center;
    gap: 6px;
    height: 23px;
    padding: 0 8px;
    color: #d3d5db;
    font-size: 11.5px;
    white-space: nowrap;
  }

  .sources-list li.selected {
    background: #2852c8;
    color: #ffffff;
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
    color: #eef3ff;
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

  .sources-list li.selected .source-flags {
    color: #e6ecfb;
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
    white-space: nowrap;
    overflow: hidden;
  }

  .toolbar-sep {
    width: 1px;
    height: 13px;
    background: #3c3f45;
    margin: 0 1px;
  }

  .mixer-channels {
    display: flex;
    flex: 1 1 auto;
    min-width: 0;
    min-height: 0;
    overflow: hidden;
  }

  .mixer-channel {
    display: flex;
    flex-direction: column;
    flex: 1 1 0;
    min-width: 0;
    min-height: 0;
    padding: 5px 8px 3px;
    border-right: 1px solid rgba(255, 255, 255, 0.06);
  }

  .mixer-channel:last-child {
    border-right: 0;
  }

  .mixer-head {
    display: flex;
    flex-direction: column;
    gap: 3px;
    flex: 0 0 auto;
    min-width: 0;
  }

  .mixer-badge {
    align-self: flex-start;
    height: 14px;
    padding: 0 5px;
    border-radius: 3px;
    background: rgba(40, 82, 200, 0.28);
    color: #aebff2;
    font-size: 9px;
    line-height: 14px;
    white-space: nowrap;
  }

  .mixer-badge.master {
    background: #2c2f38;
    color: #b3b7c2;
  }

  .mixer-name-row {
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    gap: 6px;
    min-width: 0;
  }

  .mixer-name {
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    color: #e0e2e9;
    font-size: 11px;
    font-weight: 500;
  }

  .mixer-db {
    flex: 0 0 auto;
    color: #aeb2bc;
    font-size: 10px;
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
  }

  .mixer-meter-row {
    display: flex;
    align-items: stretch;
    gap: 7px;
    flex: 1 1 auto;
    min-height: 0;
    padding: 5px 0 4px;
  }

  .vu-v-meter {
    position: relative;
    flex: 0 0 12px;
    width: 12px;
    border: 1px solid #17181d;
    background: linear-gradient(
      to top,
      #3fb950 0%,
      #3fb950 52%,
      #d6b23a 70%,
      #e5534b 86%,
      #e5534b 100%
    );
    overflow: hidden;
  }

  .vu-v-unfilled {
    position: absolute;
    top: 0;
    right: 0;
    left: 0;
    background: #15161b;
  }

  .vu-v-peak {
    position: absolute;
    right: 0;
    left: 0;
    height: 2px;
    background: #f2f4f8;
    opacity: 0.85;
  }

  .v-slider {
    position: relative;
    flex: 0 0 14px;
    width: 14px;
  }

  .v-track {
    position: absolute;
    top: 6px;
    bottom: 6px;
    left: 50%;
    width: 3px;
    transform: translateX(-50%);
    border-radius: 2px;
    background: #353841;
  }

  .v-fill {
    position: absolute;
    bottom: 6px;
    left: 50%;
    width: 3px;
    height: calc((100% - 12px) * (1 - var(--knob)));
    transform: translateX(-50%);
    border-radius: 2px;
    background: #2864b8;
  }

  .v-thumb {
    position: absolute;
    top: calc(6px + (100% - 12px) * var(--knob));
    left: 50%;
    width: 11px;
    height: 11px;
    transform: translate(-50%, -50%);
    border: 1px solid #1d1e24;
    border-radius: 3px;
    background: #4f8ee6;
  }

  .v-scale {
    display: flex;
    flex-direction: column;
    justify-content: space-between;
    flex: 0 0 auto;
    color: #8b8f9a;
    font-size: 8px;
    line-height: 1;
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
  }

  .channel-footer {
    display: flex;
    align-items: center;
    justify-content: space-between;
    flex: 0 0 16px;
    height: 16px;
    color: #aeb2bc;
  }

  .mixer-toolbar {
    justify-content: space-between;
    padding: 0 8px;
    font-size: 10.5px;
  }

  .mixer-hidden {
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    color: #b6bac4;
  }

  .mixer-toolbar-actions {
    display: inline-flex;
    align-items: center;
    gap: 8px;
    flex: 0 0 auto;
    color: #b7bac3;
  }

  .mixer-options {
    display: inline-flex;
    align-items: center;
    gap: 3px;
    color: #c7cad3;
  }

  .transitions-body {
    display: flex;
    flex-direction: column;
    gap: 6px;
    flex: 0 0 auto;
    padding: 8px 8px 6px;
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

  .controls-body {
    display: flex;
    flex-direction: column;
    gap: 5px;
    flex: 1 1 auto;
    min-height: 0;
    padding: 8px;
    overflow: hidden;
  }

  .control-row {
    display: flex;
    align-items: center;
    gap: 4px;
    flex: 0 0 25px;
    height: 25px;
    min-width: 0;
  }

  .control-row .control-button {
    flex: 1 1 auto;
    min-width: 0;
  }

  .control-button {
    display: flex;
    align-items: center;
    justify-content: center;
    flex: 0 0 25px;
    height: 25px;
    padding: 0 8px;
    border: 1px solid #1d1e24;
    border-radius: 2px;
    background: #353841;
    color: #e1e3e9;
    font-size: 11.5px;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }

  .control-gear {
    display: flex;
    align-items: center;
    justify-content: center;
    flex: 0 0 26px;
    width: 26px;
    height: 25px;
    border: 1px solid #1d1e24;
    border-radius: 2px;
    background: #353841;
    color: #d7dae2;
  }

  .statusbar {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 14px;
    flex: 0 0 24px;
    height: 24px;
    padding: 0 10px;
    border-top: 1px solid #16171b;
    background: #1b1c22;
    color: #aeb2bc;
    font-size: 10.5px;
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
    overflow: hidden;
  }

  .status-hint {
    flex: 1 1 auto;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    color: #9ba0ab;
  }

  .status-right {
    display: inline-flex;
    align-items: center;
    gap: 12px;
    flex: 0 0 auto;
    white-space: nowrap;
  }

  .signal-icon {
    display: inline-flex;
    align-items: flex-end;
    gap: 1.5px;
    height: 10px;
  }

  .signal-icon i {
    display: block;
    width: 2px;
    border-radius: 1px;
    background: #b7bbc5;
  }

  .signal-icon i:nth-child(1) {
    height: 3px;
  }

  .signal-icon i:nth-child(2) {
    height: 5px;
  }

  .signal-icon i:nth-child(3) {
    height: 7px;
  }

  .signal-icon i:nth-child(4) {
    height: 9px;
  }

  .status-item {
    display: inline-flex;
    align-items: center;
    gap: 4px;
  }

  .status-dot {
    width: 7px;
    height: 7px;
    border-radius: 50%;
    background: #e5534b;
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
    right: 0;
    left: 0;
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
    padding: 0 5px 0 8px;
    background: #2e3038;
    border-bottom: 1px solid #1d1e24;
    color: #dcdee5;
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

  .dock-title-actions {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    flex: 0 0 auto;
    color: #a9adb7;
  }

  .dock-title-icon {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    flex: 0 0 auto;
    width: 14px;
    height: 16px;
    padding: 0;
    border: 0;
    background: transparent;
    color: inherit;
    line-height: 0;
  }

  .dock-detach-btn {
    cursor: pointer;
    border-radius: 2px;
  }

  .dock-detach-btn:hover {
    color: #ffffff;
    background: rgba(255, 255, 255, 0.09);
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

  @media (max-width: 1180px) {
    .scenes-panel {
      flex-basis: 130px;
      width: 130px;
    }

    .sources-panel {
      flex-basis: 194px;
      width: 194px;
    }

    .controls-panel {
      flex-basis: 224px;
      width: 224px;
    }
  }
</style>
