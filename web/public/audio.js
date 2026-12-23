const SETUP_MS = 32_000
const HOLD_MS = 30_000
// Levels older than this belong to a call that no longer sends any.
const METER_MS = 400

// One voice call. Python owns the microphone, the speech recognition and the
// voice. This object owns the state that the floating controls show.
export class Conversation {
  constructor(send, update) {
    this.send = send
    this.update = update
    this.epoch = 0
  }
  async start(prefs, muted = prefs.start_muted === true) {
    if (this.open || prefs.voice === 'text') return
    this.open = true
    this.muted = muted
    this.mode = 'listening'
    const epoch = ++this.epoch
    const id = (this.id = crypto.randomUUID())
    this.update('Starting microphone')
    this.setupTimer = setTimeout(() => {
      if (epoch === this.epoch && !this.ready) this.end('Voice setup timed out')
    }, SETUP_MS)
    try {
      await this.send('voice_open', { id, service: prefs.voice, muted })
      if (epoch !== this.epoch) {
        // The call was cancelled while it was still opening.
        await this.send('voice_close', { id }).catch(() => {})
        return
      }
      clearTimeout(this.setupTimer)
      this.ready = true
      this.show()
    } catch (error) {
      if (epoch !== this.epoch) return
      await this.end()
      throw error
    }
  }
  show() {
    this.update(
      { speaking: 'Speaking', thinking: 'Thinking' }[this.mode] || (this.muted ? 'Muted' : 'Listening'),
    )
  }
  meter(levels) {
    this.levels = levels
    this.levelsAt = performance.now()
  }
  recent() {
    return this.open && this.levels && performance.now() - this.levelsAt < METER_MS ? this.levels : null
  }
  visualSpectra() {
    const levels = this.recent()
    if (!levels) return {}
    return { mic: this.muted ? undefined : levels.mic_bands, reply: levels.reply_bands }
  }
  visualLevels() {
    const levels = this.recent()
    if (!levels) return { input: 0, output: 0 }
    return { input: this.muted ? 0 : levels.input || 0, output: levels.output || 0 }
  }
  receive(e) {
    if (!this.open || (e.id && e.id !== this.id)) return
    switch (e.type) {
      case 'mode':
        this.mode = e.mode
        if (this.ready) this.show()
        break
      case 'turn':
      case 'interrupt':
        this.mode = 'listening'
        if (this.ready) this.show()
        break
      case 'requested_stop':
        this.stopSpeaking()
        break
      case 'ended':
        this.end(e.message || 'Call ended')
        break
      case 'error':
        this.update(e.message)
        break
      case 'text':
        if (e.final || e.segmentId)
          this.update(null, {
            id: this.id,
            role: e.role,
            text: e.text,
            final: !!e.final,
            ...(e.segmentId ? { segmentId: e.segmentId } : {}),
          })
        break
    }
  }
  interrupt() {
    if (!this.open || this.mode !== 'speaking') return false
    this.mode = 'listening'
    this.show()
    this.send('voice_input', { id: this.id, kind: 'interrupt', value: '' }).catch(() => {})
    return true
  }
  stopSpeaking() {
    // Space may arrive from the console after the user has already released.
    // Only an explicit mic gesture may reopen a muted microphone.
    if (this.hold) return this.releaseTalk()
    if (this.interrupt() || this.muted) return
    this.changeMute(true).catch(() => {})
  }
  beginTalk() {
    if (!this.open || !this.ready || !this.muted || this.hold) return false
    const hold = (this.hold = {})
    this.interrupt()
    hold.limit = setTimeout(() => {
      if (this.hold === hold) this.releaseTalk()
    }, HOLD_MS)
    this.changeMute(false).catch(() => {})
    return true
  }
  releaseTalk() {
    if (!this.hold) return
    clearTimeout(this.hold.limit)
    this.hold = null
    this.changeMute(true).catch(() => {})
  }
  async toggleMute() {
    if (this.hold) return this.releaseTalk()
    if (this.open && !this.ready) return this.end('Voice setup cancelled')
    return this.changeMute(!this.muted)
  }
  // Python handles these in the order in which they were sent, so a quick
  // press and release cannot leave the microphone open.
  async changeMute(muted) {
    if (!this.open || !this.ready) return
    const epoch = this.epoch
    this.muted = muted
    this.show()
    try {
      await this.send('voice_input', { id: this.id, kind: 'mute', value: muted ? '1' : '0' })
    } catch (error) {
      // An unknown microphone state must not look like a muted one.
      if (epoch === this.epoch) await this.end('Microphone stopped')
      throw error
    }
  }
  async end(reason = 'Voice off') {
    if (!this.open) return
    this.open = this.ready = this.muted = false
    this.epoch++
    clearTimeout(this.setupTimer)
    clearTimeout(this.hold?.limit)
    this.hold = this.levels = null
    const id = this.id
    this.id = null
    this.update(reason)
    await this.send('voice_close', { id }).catch(() => {})
  }
}
