import { $, all, icon, voices } from './layout.js'
import { soundField } from './soundfield.js'

export function greeting(name, zone) {
  let hour
  try {
    hour = Number(
      new Intl.DateTimeFormat('en-GB', {
        hour: '2-digit',
        hourCycle: 'h23',
        timeZone: zone && zone !== 'local' ? zone : undefined,
      }).format(new Date()),
    )
  } catch {
    hour = new Date().getHours()
  }
  const period = hour < 5 ? 'evening' : hour < 12 ? 'morning' : hour < 18 ? 'afternoon' : 'evening'
  const who = name?.trim().replace(/[\u2013\u2014]/g, '-')
  return who ? ['Hello, ', who + '.'] : ['Good ', period + '.']
}
export function voiceControls({ floating, send, read, readSpectra, state, save, config, notify, navigate }) {
  const redraw = soundField($('.wave'), floating ? 'bars' : 'ribbon', () => {
    const status = read()
    if (status.active) {
      const { mic, reply } = readSpectra()
      return { ...status, bands: status.text === 'Speaking' ? reply : mic }
    }
    return status
  })
  const redrawChannels = floating ? [] : [
    soundField($('.input-wave'), 'input', () => {
      const { active, muted, input } = read()
      return { active, level: input, bands: readSpectra().mic, muted }
    }),
    soundField($('.output-wave'), 'output', () => {
      const { active, output } = read()
      return { active, level: output, bands: readSpectra().reply }
    }),
  ]
  const chooser = $('#voice-chooser')
  const menu = $('.voice-menu')
  const clock = $('.call-time')
  const mute = $('.mute')
  let started = 0,
    tick,
    monitor,
    lastSampleAt = 0,
    lastMuteIcon = '',
    lastMeterKey = ''
  function duration() {
    const seconds = Math.floor((performance.now() - started) / 1000)
    clock.textContent =
      String(Math.floor(seconds / 60)).padStart(2, '0') + ':' + String(seconds % 60).padStart(2, '0')
  }
  function redrawMeters() {
    redraw()
    for (const updateChannel of redrawChannels) updateChannel()
  }
  function sampleMeter(force = false) {
    if (!floating) return
    const now = performance.now()
    if (!force && now - lastSampleAt < 20) return
    const { active, id, input, output, text, muted } = read()
    if (!active || !id) return
    lastSampleAt = now
    const bands = readSpectra()
    const mic = Math.round(Math.min(1, input) * 100) / 100
    const reply = Math.round(Math.min(1, output) * 100) / 100
    const hasBands = bands.mic?.some(Boolean) || bands.reply?.some(Boolean) || false
    const key = [id, mic, reply, text, muted, hasBands].join('|')
    if (key === lastMeterKey && !mic && !reply && !hasBands) return
    redraw()
    lastMeterKey = key
    send('voice_meter', {
      id, input: mic, output: reply, status: text, muted,
      mic_bands: bands.mic && Array.from(bands.mic),
      reply_bands: bands.reply && Array.from(bands.reply),
    }).catch(() => {})
  }
  function update() {
    const { active, muted } = read()
    if (active && !tick) {
      started = performance.now()
      duration()
      tick = setInterval(duration, 1000)
      if (floating) monitor = setInterval(() => sampleMeter(), 32)
    } else if (!active && tick) {
      clearInterval(monitor)
      clearInterval(tick)
      tick = monitor = null
      lastSampleAt = 0
      lastMeterKey = ''
    }
    clock.hidden = !active
    clock.title = 'Call duration'
    mute.hidden = !active
    mute.title = muted ? 'Unmute microphone' : 'Mute microphone'
    mute.setAttribute('aria-label', mute.title)
    mute.setAttribute('aria-pressed', String(!!muted))
    const nextMuteIcon = muted ? 'microphone-slash' : 'microphone'
    if (nextMuteIcon !== lastMuteIcon) {
      lastMuteIcon = nextMuteIcon
      mute.innerHTML = icon(nextMuteIcon)
    }
    if (!floating) {
      menu.disabled = !!active
      if (menu.disabled && chooser.open) chooser.close()
      const title = $('#session-name')
      const progress = {
        paused: ['You’re in ', 'control.'],
        review: ['Review ', 'action.'],
        running: ['Working', '…'],
      }
      const [first, emphasis] =
        progress[state().state] ||
        (active
          ? muted
            ? ['Mic ', 'muted.']
            : read().text === 'Speaking'
              ? ['Speaking.', '']
              : ['Voice ', 'session.']
          : greeting(state().prefs.display_name, state().prefs.timezone))
      if (title.textContent !== first + emphasis) {
        const highlight = document.createElement('em')
        highlight.textContent = emphasis
        title.replaceChildren(first, highlight)
        title.title = first + emphasis
        title.classList.toggle('long-name', title.textContent.length > 15)
        title.classList.toggle('very-long', title.textContent.length > 21)
      }
    }
    redrawMeters()
  }
  async function choose() {
    if (read().active) return
    if (floating) return navigate('choose-voice')
    if (chooser.open) return
    if (config.dirty()) {
      await navigate()
      notify('Save or discard your connection changes first.')
      return
    }
    for (const b of all('#voice-chooser [data-service]')) {
      b.setAttribute('aria-pressed', String(state().prefs.voice === b.dataset.service))
    }
    chooser.showModal()
    chooser.querySelector('[aria-pressed="true"]')?.focus({ preventScroll: true })
  }
  async function select(key) {
    if (read().active || chooser.inert) return
    if (!Object.hasOwn(voices, key)) throw Error('Choose a voice service.')
    chooser.inert = true
    try {
      if (key !== state().prefs.voice) await save({ voice: key })
      chooser.close()
    } finally {
      chooser.inert = false
    }
  }
  return { update, redrawMeters, sampleMeter, choose, select, close: () => chooser?.close() }
}
