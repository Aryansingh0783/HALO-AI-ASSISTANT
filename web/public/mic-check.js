// Python opens the microphone and sends the level. Two views offer this test,
// so each one reacts only to the test that it started.
export class MicCheck {
  constructor(send, update) {
    this.send = send
    this.update = update
  }
  finish(message, failed = false) {
    this.active = false
    this.update({ active: false, level: 0, message, failed })
  }
  async start() {
    if (this.active) return
    this.active = true
    this.update({ active: true, level: 0, message: 'Opening the microphone…', failed: false })
    try {
      await this.send('mic_test', { action: 'start' })
    } catch (error) {
      if (this.active) this.finish(String(error?.message || error), true)
    }
  }
  stop(message = '') {
    if (!this.active) return
    this.finish(message)
    this.send('mic_test', { action: 'stop' }).catch(() => {})
  }
  receive({ active, level, message }) {
    if (!this.active) return
    if (active)
      this.update({ active: true, level: level || 0, message: message || 'Speak into your microphone…', failed: false })
    else this.finish(message || '')
  }
}
