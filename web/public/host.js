// Stands in for the Tauri API. Python answers every call and sends every event.
let nextCall = 0
const waiting = new Map()
const host = new Promise((resolve) => {
  new QWebChannel(qt.webChannelTransport, (channel) => {
    const page = channel.objects.host
    page.replied.connect((id, ok, body) => {
      const call = waiting.get(id)
      waiting.delete(id)
      if (!call) return
      if (ok) call.resolve(JSON.parse(body))
      else call.reject(JSON.parse(body))
    })
    resolve(page)
  })
})

export async function invoke(_command, { op, data }) {
  const page = await host
  return new Promise((resolve, reject) => {
    const id = ++nextCall
    waiting.set(id, { resolve, reject })
    page.control(id, op, JSON.stringify(data ?? {}))
  })
}

export async function listen(_name, handler) {
  const page = await host
  page.desk.connect((body) => handler({ payload: JSON.parse(body) }))
}
