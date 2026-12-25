// A cursor leaves a short wake, as if it had touched the lake. There is
// no replacement cursor; the overlay never receives input or focus.
;(() => {
  const screen = document.createElement('canvas')
  screen.setAttribute('aria-hidden', 'true')
  screen.className = 'wake'
  const ctx = screen.getContext('2d')
  if (!ctx) return
  document.body.append(screen)
  const maxAge = 480,
    waveAge = 920
  const points = [],
    waves = []
  let loop = 0,
    paused = document.documentElement.classList.contains('still')
  const radius = () => (innerWidth < 680 ? 64 : 98)
  function resize() {
    const dpi = Math.min(1.5, devicePixelRatio || 1)
    screen.width = Math.round(innerWidth * dpi)
    screen.height = Math.round(innerHeight * dpi)
    ctx.setTransform(dpi, 0, 0, dpi, 0, 0)
    ctx.lineCap = 'round'
    ctx.lineJoin = 'round'
  }
  function clear() {
    ctx.clearRect(0, 0, innerWidth, innerHeight)
  }
  function stop() {
    cancelAnimationFrame(loop)
    loop = 0
    points.length = 0
    waves.length = 0
    clear()
  }
  function draw(time) {
    loop = 0
    clear()
    while (points.length && time - points[0].time > maxAge) points.shift()
    while (waves.length && time - waves[0].time > waveAge) waves.shift()
    if (points.length > 1) {
      const end = points[points.length - 1]
      const fade = Math.max(0, 1 - (time - end.time) / maxAge)
      const hue = ['71,139,239', '48,184,204', '109,148,247']
      // A tapered pair of curves diverges from the path as the wave ages.
      for (let j = 1; j < points.length; j++) {
        const a = points[j - 1],
          b = points[j]
        const t = Math.max(0, (time - b.time) / maxAge)
        const s = 1 - t,
          f = Math.min(1, (points.length - j) / 3)
        const distance = 1 + Math.sin(Math.PI * t) * 12
        if (b.break) continue
        for (let band = -1; band <= 1; band++) {
          const off = band * distance
          const intensity = fade * f * s
          ctx.strokeStyle = 'rgba(' + hue[band + 1] + ',' + (band === 0 ? 0.24 : 0.46) * intensity + ')'
          ctx.lineWidth = band === 0 ? 1 + 10 * s : 0.5 + 1.9 * s
          ctx.beginPath()
          ctx.moveTo(a.x + off * a.nx, a.y + off * a.ny)
          ctx.lineTo(b.x + off * b.nx, b.y + off * b.ny)
          ctx.stroke()
        }
      }
    }
    for (const w of waves) {
      const age = Math.max(0, (time - w.time) / waveAge)
      for (let i = 0; i < 3; i++) {
        const phase = (age - 0.105 * i) / (1 - 0.105 * i)
        if (phase <= 0 || phase >= 1) continue
        const r = radius() * (1 - Math.pow(1 - phase, 2.7))
        const alpha = 0.52 * (1 - phase) ** 2
        ctx.beginPath()
        ctx.ellipse(w.x, w.y, r, r * (0.53 + 0.32 * (1 - phase)), -0.12, 0, 2 * Math.PI)
        ctx.strokeStyle = 'rgba(46,149,231,' + alpha + ')'
        ctx.lineWidth = 5 - 4 * phase
        ctx.stroke()
        ctx.lineWidth = 1.3
        ctx.strokeStyle = 'rgba(255,255,255,' + alpha + ')'
        ctx.stroke()
      }
    }
    if (points.length || waves.length) start()
  }
  function start() {
    if (!loop && !paused && !document.hidden) loop = requestAnimationFrame(draw)
  }
  addEventListener(
    'pointermove',
    (e) => {
      if (paused || document.hidden || e.pointerType !== 'mouse' || e.buttons) return
      const x = e.clientX,
        y = e.clientY
      const time = performance.now()
      const a = points.at(-1)
      const dx = a ? x - a.x : 0,
        dy = a ? y - a.y : 0
      const len = Math.hypot(dx, dy)
      if (a && len < 3) return
      const skip = !a || len > 140 || time - a.time > 90
      points.push({ x, y, time, nx: skip ? 0 : -dy / len, ny: skip ? 0 : dx / len, break: skip })
      if (points.length > 54) points.shift()
      start()
    },
    { passive: true },
  )
  addEventListener(
    'pointerdown',
    (e) => {
      if (paused || document.hidden || e.button !== 0 || e.target.closest('input')) return
      // The actual water already refracts at this point.
      const lake = document.querySelector('#lake')?.getBoundingClientRect()
      if (
        lake &&
        e.target.closest('#home') &&
        e.clientY > lake.y + lake.height * 0.709 &&
        e.clientY <= lake.bottom
      )
        return
      waves.push({ x: e.clientX, y: e.clientY, time: performance.now() })
      if (waves.length > 5) waves.shift()
      start()
    },
    { passive: true },
  )
  addEventListener('resize', resize)
  document.addEventListener('visibilitychange', stop)
  document.addEventListener('repo:motion', (e) => {
    paused = e.detail
    if (paused) stop()
  })
  resize()
})()
