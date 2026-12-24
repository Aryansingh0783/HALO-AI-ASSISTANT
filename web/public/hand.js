const FINGERS = [
  [0, 1, 2, 3, 4],
  [0, 5, 6, 7, 8],
  [9, 10, 11, 12],
  [13, 14, 15, 16],
  [0, 17, 18, 19, 20],
  [5, 9, 13, 17],
]
const NAMES = { thumbs_up: 'Thumbs up', fist: 'Fist', open: 'Open hand' }

// Draws the points of the hand like a mirror. The picture itself never reaches this page.
export function handView(canvas) {
  const g = canvas.getContext('2d')
  function show(points, pose) {
    const { width, height } = canvas
    g.clearRect(0, 0, width, height)
    if (!points) return
    const color = getComputedStyle(canvas).color
    const at = points.map(([x, y]) => [(1 - x) * width, y * height])
    g.strokeStyle = g.fillStyle = color
    g.lineWidth = 3
    g.lineCap = g.lineJoin = 'round'
    g.globalAlpha = 0.55
    for (const finger of FINGERS) {
      g.beginPath()
      for (const i of finger) g.lineTo(...at[i])
      g.stroke()
    }
    g.globalAlpha = 1
    for (const [x, y] of at) {
      g.beginPath()
      g.arc(x, y, 4, 0, Math.PI * 2)
      g.fill()
    }
    if (NAMES[pose]) {
      g.font = '500 15px ' + getComputedStyle(canvas).fontFamily
      g.fillText(NAMES[pose], 14, 26)
    }
  }
  return { show }
}
