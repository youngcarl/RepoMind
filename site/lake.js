// The photograph stays in CSS. Only the moving parts are painted over it.
;(() => {
  const hero = document.querySelector('#home')
  const sculpture = hero.querySelector('.sculpture')
  const mobile = matchMedia('(max-width: 740px)')
  const root = document.documentElement
  const canvas = document.createElement('canvas')
  canvas.id = 'lake'
  canvas.setAttribute('aria-hidden', 'true')
  canvas.style.cssText = 'position:absolute;inset:0;width:100%;height:100%;pointer-events:none'
  const ctx = canvas.getContext('2d')
  const texture = document.createElement('canvas')
  const img = new Image()
  const { sin, cos, min, max, PI } = Math
  const wakes = []
  // Positions in the original photograph, normalized to a 1200 x 600 grid.
  const birds = [
    [529, 105, 1],
    [576, 134, 0.84],
    [684, 146, 0.72],
  ]
  let w, h, shore, left, top, width, height, scale
  let frame,
    last,
    visible = false,
    t = 0
  let paused =
    root.classList.contains('still') ||
    (matchMedia('(prefers-reduced-motion: reduce)').matches && !root.classList.contains('resumed'))

  function resize() {
    const host = mobile.matches ? sculpture : hero
    if (canvas.parentNode !== host) host.prepend(canvas)
    if (!img.naturalWidth) return
    const box = host.getBoundingClientRect()
    if (!box.width || !box.height) return
    scale = min(devicePixelRatio, 2, 1760 / box.width, 1000 / box.height)
    w = canvas.width = Math.round(box.width * scale)
    h = canvas.height = Math.round(box.height * scale)
    // Match center / 100% 100% on desktop and 82% 50% / cover in the mobile panel.
    width = mobile.matches ? max(w, h * 2) : w
    height = mobile.matches ? width / 2 : h
    left = (w - width) * 0.82
    top = (h - height) / 2
    shore = Math.round(top + height * 0.709)
    wakes.length = 0
    // Leave the hull untouched. Mirror a narrow margin for lateral refraction.
    texture.width = w + 48
    texture.height = h - shore
    const src = texture.getContext('2d')
    src.drawImage(img, left + 24, top - shore, width, height)
    src.scale(-1, 1)
    src.drawImage(img, left - 24, top - shore, width, height)
    src.drawImage(img, left - 24 - 2 * w, top - shore, width, height)
    if (visible && (!paused || t)) paint()
    sync()
  }

  function sky() {
    ctx.clearRect(0, 0, w, shore)
    // Replace the three printed silhouettes with adjacent sky, then animate
    // a flock along the same arc. Retain the mobile panel's white gradient.
    for (const [x, y] of birds) {
      const px = left + (width * (x - 7)) / 1200
      const py = top + (height * (y - 4)) / 600
      const pw = (width * 14) / 1200
      const ph = (height * 8) / 600
      ctx.drawImage(
        img,
        ((x - 8) * img.width) / 1200,
        ((y - 4) * img.height) / 600,
        1,
        (8 * img.height) / 600,
        px,
        py,
        pw,
        ph,
      )
      if (mobile.matches) {
        ctx.fillStyle = 'rgba(255,255,255,' + max(0, 1 - py / (h * 0.43)) + ')'
        ctx.fillRect(px, py, pw, ph)
      }
    }
    ctx.fillStyle = '#193b56'
    for (const [x, y, size] of birds) {
      const phase = (t * 0.047 + (x - 290) / 850) % 1
      const px = w * (0.24 + phase * 0.7)
      const py = h * (y / 600 - 0.034 * sin(PI * phase) + 0.014 * sin(phase * 12 + size))
      const flap = sin(t * 7 + x) * max(0, sin(t * 1.42 + x / 180))
      const span = min(w / 41, 12 * scale) * size
      ctx.save()
      ctx.globalAlpha = min(0.86, phase * 9, (1 - phase) * 8)
      ctx.translate(px, py)
      ctx.rotate(0.16 * sin(t * 1.4 + y))
      ctx.scale(span, span)
      const tip = -0.22 + 0.57 * flap
      ctx.beginPath()
      ctx.moveTo(-1, tip)
      ctx.quadraticCurveTo(-0.48, tip - 0.12, 0, -0.06)
      ctx.quadraticCurveTo(0.48, tip - 0.12, 1, tip)
      ctx.quadraticCurveTo(0.48, tip + 0.026, 0, 0.13)
      ctx.quadraticCurveTo(-0.48, tip + 0.026, -1, tip)
      ctx.fill()
      ctx.restore()
    }
  }

  function water() {
    const depth = h - shore
    const stride = max(1, Math.round(depth / 175))
    for (let y = 0; y < depth; y += stride) {
      const f = y / depth
      const row = Math.log1p(4 * f)
      const wave = sin(row * 42 - t * 2.6) + 0.54 * sin(row * 75 - t * 3.1)
      const dx = (1 - Math.exp(-f * 28)) * (2 + 6 * f) * (wave + 0.65 * cos(row * 17 + t * 1.8))
      const dy = depth * f * (0.014 * wave + 0.006 * sin(row * 12 + t))
      const sy = min(depth - stride, max(0, y + dy))
      ctx.drawImage(texture, 24 + dx, sy, w, stride, 0, shore + y, w, stride)
    }
    // Shallow, intermittent specular streaks travel at different speeds.
    ctx.fillStyle = '#fffdf4'
    for (let i = 0; i < 95; i++) {
      const f = (i * 0.754877) % 1
      const pulse = sin(i * 19 + t * (1.6 + f))
      if (pulse <= 0) continue
      const x = w * ((i * 0.618034) % 1) + 9 * scale * sin(t + i)
      const y = shore + f * depth + scale * 1.5 * sin(i - 2 * t)
      ctx.globalAlpha = 0.66 * pulse ** 3
      ctx.beginPath()
      ctx.ellipse(x, y, scale * (2 + 11 * f) * pulse, scale * (0.45 + f * 0.52), 0, 0, 2 * PI)
      ctx.fill()
    }
    ctx.globalAlpha = 1
  }

  function ripples() {
    if (!wakes.length) return
    ctx.save()
    ctx.beginPath()
    ctx.rect(0, shore, w, h - shore)
    ctx.clip()
    for (const wake of wakes) {
      const age = t - wake.start
      const { x, y } = wake
      for (let j = 0; j < 3; j++) {
        const r = scale * (119 * Math.sqrt(age + 0.01) - 10 - j * 13)
        if (r < 2) continue
        const opacity = (1 - age / 1.6) ** 2 * (1 - j * 0.23)
        ctx.globalAlpha = opacity
        // Refract the photo through the expanding outer crest. Sample only
        // its bounding box, never the entire hero or the canvas being drawn.
        if (j === 0 && r > 10 * scale) {
          ctx.save()
          ctx.beginPath()
          ctx.ellipse(x, y, r, r * 0.32, 0, 0, PI * 2)
          ctx.moveTo(x + r - 8 * scale, y)
          ctx.ellipse(x, y, r - 8 * scale, r * 0.32 - 3 * scale, 0, 0, PI * 2)
          ctx.clip('evenodd')
          const inset = 6 * scale * opacity
          const sy = r * 0.32
          ctx.drawImage(
            texture,
            x - r + inset + 24,
            y - shore - sy + inset * 0.5,
            (r - inset) * 2,
            2 * sy - inset,
            x - r,
            y - sy,
            r * 2,
            sy * 2,
          )
          ctx.restore()
        }
        ctx.lineWidth = scale * (1.5 - 0.25 * j)
        ctx.strokeStyle = '#3277ae77'
        ctx.beginPath()
        ctx.ellipse(x, y, r, r * 0.32, 0, 0, PI * 2)
        ctx.stroke()
        ctx.strokeStyle = '#ffffffeb'
        ctx.beginPath()
        ctx.ellipse(x, y + scale, r, r * 0.32, 0, 0, PI * 2)
        ctx.stroke()
      }
    }
    ctx.restore()
  }

  function paint() {
    while (wakes.length && t - wakes[0].start > 1.6) wakes.shift()
    sky()
    water()
    ripples()
  }
  function tick(now) {
    if (now - last >= 32) {
      t += min((now - last) / 1000, 0.08)
      last = now
      paint()
    }
    frame = requestAnimationFrame(tick)
  }
  function sync() {
    cancelAnimationFrame(frame)
    if (!visible || paused || document.hidden || !w) return
    last = performance.now()
    frame = requestAnimationFrame(tick)
  }
  function disturb(e) {
    if (!visible || paused || !w || document.hidden) return
    const prev = wakes[wakes.length - 1]
    if (prev && t - prev.start < 0.115) return
    const box = canvas.getBoundingClientRect()
    const x = (e.clientX - box.left) * scale
    const y = (e.clientY - box.top) * scale
    if (y < shore || y > h || e.target.closest('button,a')) return
    if (prev && e.type === 'pointermove' && Math.hypot(x - prev.x, y - prev.y) < 14 * scale) return
    if (wakes.length >= 7) wakes.shift()
    wakes.push({ x, y, start: t })
  }
  hero.addEventListener('pointermove', disturb, { passive: true })
  hero.addEventListener('pointerdown', disturb, { passive: true })
  document.addEventListener('visibilitychange', sync)
  document.addEventListener('repo:motion', (event) => {
    paused = event.detail || root.classList.contains('still')
    sync()
  })
  new IntersectionObserver(([entry]) => {
    visible = entry.isIntersecting
    sync()
  }).observe(canvas)
  new ResizeObserver(resize).observe(canvas)
  mobile.addEventListener('change', resize)
  resize()
  img.onload = resize
  img.src = 'lake.webp'
})()
