// Three liquid glass planes. The surfaces are computed once, then displaced
// in scanlines; the lake reflects the same composited frame, not a second scene.
;(() => {
  const canvas = document.querySelector('#glass')
  const hero = document.querySelector('#home')
  const ctx = canvas.getContext('2d')
  if (!ctx) return
  const { sin, cos, floor, min, max, abs, PI } = Math
  const clamp = (n) => min(1, max(0, n))
  const blend = (a, b, t) => a + t * (b - a)
  let seed = 3291
  const field = Float32Array.from({ length: 65536 }, () => {
    seed = (1664525 * seed + 1013904223) >>> 0
    return seed / 4294967296
  })
  function noise(x, y) {
    let a = floor(x),
      b = floor(y),
      f = x - a,
      g = y - b
    const i = (a & 255) + (b & 255) * 256
    f = f * f * (3 - 2 * f)
    g = g * g * (3 - 2 * g)
    return blend(
      blend(field[i], field[(i + 1) & 65535], f),
      blend(field[(i + 256) & 65535], field[(i + 257) & 65535], f),
      g,
    )
  }
  const palettes = [
    ['042898', '073cdc', '0571f7', '32affa', '8de9ff', 'eafaff'],
    ['006775', '079eab', '18cabb', '6ae9d0', 'b4f9e5', 'f6fffa'],
    ['ee8640', 'ffaa65', 'ffc28a', 'ffdcaf', 'ffefcb', 'fffdf7'],
  ]
  const rims = [
    ['#0053c5', '#56ceff', '#0a4dbe', '#71ebff', '#0d57f2'],
    ['#117e83', '#b2ffff', '#0eaa9f', '#eafff7', '#0ea0af'],
    ['#e89151', '#fffbdb', '#f8a969', '#fffde5', '#ffb262'],
  ]
  const rgb = (hex) => [0, 2, 4].map((i) => parseInt(hex.slice(i, i + 2), 16))
  const makeCanvas = () => document.createElement('canvas')
  function liquid(layer) {
    const c = makeCanvas(),
      w = (c.width = 760),
      h = (c.height = 240)
    const g = c.getContext('2d'),
      pixels = g.createImageData(w, h)
    const colors = palettes[layer].map(rgb)
    for (let y = 0; y < h; y++)
      for (let x = 0; x < w; x++) {
        const u = x / w,
          v = y / h,
          p = u * 6 + 45 * layer,
          q = v * 3.4
        const f = noise(p * 0.7, q * 0.9),
          d = noise(13 + p * 1.6, q * 2.2 + f * 2.6)
        const w1 = p + f * 2.3 + d * 0.55,
          w2 = q + f * 1.6 + d * 0.4
        const a = noise(w1, w2),
          b = noise(w1 * 2, w2 * 2),
          e = noise(4 * w1 + 9, 6 * w2 + a)
        const line = a * 0.62 + b * 0.27 + e * 0.11,
          band = cos(line * 32 + 2 * sin(u * 13 + v * 5))
        const light = clamp(1 - abs(band) * 3)
        const ridge = clamp((band - 0.65) * 3)
        const shade = clamp(
          (line - 0.48) * 1.48 +
            0.48 +
            0.1 * cos(u * 13 + v * 3) +
            0.14 * (0.6 - v) +
            (layer === 2 ? 0.09 : -0.08) +
            0.25 * ridge,
        )
        const value = 4.997 * shade
        const j = floor(value),
          highlight = 0.06 + 0.43 * light * light + 0.18 * ridge * ridge
        for (let k = 0; k < 3; k++)
          pixels.data[4 * (y * w + x) + k] = blend(
            blend(colors[j][k], colors[j + 1][k], value - j),
            255,
            highlight,
          )
        pixels.data[4 * (y * w + x) + 3] = 255
      }
    g.putImageData(pixels, 0, 0)
    return c
  }
  const mirror = makeCanvas(),
    reflection = mirror.getContext('2d')
  const skins = palettes.map((_, i) => liquid(i))
  function path(r, h) {
    const p = new Path2D()
    p.moveTo(-r * 0.88, -h * 0.12)
    p.lineTo(-r * 0.15, -h * 0.9)
    p.quadraticCurveTo(0, -h * 1.04, r * 0.15, -h * 0.9)
    p.lineTo(r * 0.88, -h * 0.12)
    p.quadraticCurveTo(r * 1.09, h * 0.07, r * 0.89, h * 0.205)
    p.lineTo(r * 0.16, h * 0.944)
    p.quadraticCurveTo(0, h * 1.1, -r * 0.16, h * 0.944)
    p.lineTo(-r * 0.89, h * 0.205)
    p.quadraticCurveTo(-r * 1.09, h * 0.07, -r * 0.88, -h * 0.12)
    p.closePath()
    return p
  }
  function plane(i, x, y, r, h, angle, t) {
    const shape = path(r, h),
      thick = r * 0.034
    const rim = ctx.createLinearGradient(-r, 0, r, 0)
    ;[0, 0.06, 0.177, 0.28, 0.484, 0.51, 0.545, 0.72, 0.79, 0.91, 1].forEach((u, k) =>
      rim.addColorStop(u, rims[i][[0, 1, 2, 3, 0, 1, 2, 4, 3, 4, 1][k]]),
    )
    ctx.save()
    ctx.translate(x, y)
    ctx.rotate(angle)
    ctx.save()
    ctx.translate(0, thick)
    ctx.shadowColor = ['#0653b950', '#008d8755', '#ed95374a'][i]
    ctx.shadowBlur = r * 0.066
    ctx.shadowOffsetY = r * 0.032
    ctx.fillStyle = rim
    ctx.fill(shape)
    ctx.restore()
    ctx.fillStyle = rim
    for (let k = thick; k > 0; k -= 1.7) {
      ctx.save()
      ctx.translate(0, k)
      ctx.fill(shape)
      ctx.restore()
    }
    ctx.save()
    ctx.clip(shape)
    ctx.fillStyle = '#fff'
    ctx.fillRect(-r, -h * 1.1, 2 * r, h * 2.2)
    ctx.globalAlpha = [0.98, 0.965, 0.93][i]
    // Slowly moving caustics inside the polished surface.
    const steps = 100
    for (let j = 0; j < steps; j++) {
      const v = j / steps
      const u = 38 + 16 * sin(v * 6 + t * 0.33) + 8 * sin(v * 18 + t * 0.48) + 5 * cos(v * 33 - t * 0.53)
      const sy = 9 + 220 * v + 5 * sin(v * 7 + t * 0.5) + 2 * cos(v * 21 + t * 0.55)
      ctx.drawImage(skins[i], u, sy, 684, 3, -r, h * (2.15 * v - 1.08), 2 * r, (h * 2.15) / steps + 1)
    }
    ctx.globalAlpha = 1
    const depth = ctx.createLinearGradient(0, -h, 0, h)
    depth.addColorStop(0, '#ffffffaf')
    depth.addColorStop(0.27, '#ffffff18')
    depth.addColorStop(0.73, '#ffffff00')
    depth.addColorStop(1, '#ffffff6c')
    ctx.fillStyle = depth
    ctx.fillRect(-r, -h * 1.1, r * 2, h * 2.2)
    const drift = r * 0.52 * sin(t * 0.38)
    const shimmer = ctx.createLinearGradient(-r + drift, -h, r + drift, h)
    ;[
      [0, 0],
      [0.33, 0],
      [0.44, 0.19],
      [0.45, 0.01],
      [0.51, 0.36],
      [0.62, 0],
      [1, 0],
    ].forEach(([u, v]) => shimmer.addColorStop(u, 'rgba(255,255,255,' + v + ')'))
    ctx.fillStyle = shimmer
    ctx.fillRect(-r, -h * 1.1, r * 2, h * 2.2)
    ctx.lineWidth = r * 0.049
    ctx.strokeStyle = '#ffffff61'
    ctx.stroke(shape)
    ctx.restore()
    ctx.strokeStyle = '#fffffff2'
    ctx.lineWidth = max(r * 0.011, 1.5)
    ctx.stroke(shape)
    ctx.restore()
  }
  let w,
    h,
    r,
    depth,
    spread,
    level,
    cx,
    clock = 0,
    prev = 0,
    visible = true,
    paused = false,
    frame = 0
  let tx = 0,
    ty = 0,
    px = 0,
    py = 0
  function resize() {
    const box = canvas.getBoundingClientRect(),
      d = min(window.devicePixelRatio || 1, 1.6, 1450 / box.width)
    w = canvas.width = Math.round(box.width * d)
    h = canvas.height = Math.round(box.height * d)
    const compact = matchMedia('(max-width:740px)').matches
    mirror.width = w
    mirror.height = h
    cx = w * 0.5
    r = min(w * (compact ? 0.421 : 0.357), h * 0.462)
    depth = r * 0.288
    spread = min(r * 0.369, h * 0.15)
    level = h * (compact ? 0.406 : 0.428)
    render()
  }
  function render() {
    ctx.clearRect(0, 0, w, h)
    const t = clock
    px += 0.068 * (tx - px)
    py += 0.068 * (ty - py)
    const sea = level + spread + depth + r * 0.087
    const shade = ctx.createRadialGradient(cx, sea, 0, cx, sea, r * 0.98)
    shade.addColorStop(0, '#106dd750')
    shade.addColorStop(1, '#0872eb00')
    ctx.save()
    ctx.translate(0, sea * 0.86)
    ctx.scale(1, 0.14)
    ctx.fillStyle = shade
    ctx.fillRect(0, sea - r, w, r * 2)
    ctx.restore()
    for (let i = 0; i < 3; i++) {
      const phase = t * 1.09 + i * 0.57
      plane(
        i,
        cx + r * (0.01 * cos(phase) + px * 0.031 * i),
        level + (1 - i) * spread + r * (0.016 * sin(phase) + py * 0.022 * i),
        r,
        depth * (1 + 0.038 * py + 0.017 * cos(phase)),
        px * 0.036 + 0.009 * sin(phase * 0.71),
        t + i * 6,
      )
    }
    reflection.globalCompositeOperation = 'copy'
    reflection.drawImage(canvas, 0, 0)
    // Sample backwards towards the sky. Uneven rows break up the reflection.
    for (let y = Math.ceil(sea); y < h; y += 2) {
      const f = (y - sea) / (h - sea),
        n = noise(y * 0.13, t * 1.32) - 0.5
      const dx = r * (0.065 * sin(y * 0.14 + t) + n * 0.36) * (0.23 + 1.3 * f)
      const sy = sea - 1 - (y - sea) * 2.22 + n * 20 - 4 * cos(y * 0.26 - t * 1.44)
      if (sy < 0 || sy >= sea - 3) continue
      ctx.globalAlpha =
        (0.44 + 0.31 * noise(y * 0.31 + 20, t * 1.46)) * (1 - f * f) * (0.88 + 0.12 * sin(y * 0.68))
      ctx.drawImage(mirror, 0, sy, w, 3, dx, y, w, 2)
    }
    ctx.globalAlpha = 1
  }
  function tick(now) {
    if (now - prev >= 1000 / 32) {
      clock += min(0.066, (now - prev) / 1000)
      prev = now
      render()
    }
    frame = requestAnimationFrame(tick)
  }
  function sync() {
    cancelAnimationFrame(frame)
    if (visible && !paused && !document.hidden) {
      prev = performance.now()
      frame = requestAnimationFrame(tick)
    }
  }
  hero.addEventListener('pointermove', (e) => {
    if (paused || e.pointerType === 'touch') return
    const b = canvas.getBoundingClientRect()
    tx = 2 * clamp((e.clientX - b.left) / b.width) - 1
    ty = 2 * clamp((e.clientY - b.top) / b.height) - 1
  })
  hero.addEventListener('pointerleave', () => {
    tx = ty = 0
  })
  document.addEventListener('visibilitychange', sync)
  document.addEventListener('repo:motion', (e) => {
    paused = e.detail
    sync()
  })
  new IntersectionObserver((entries) => {
    visible = entries[0].isIntersecting
    sync()
  }).observe(canvas)
  new ResizeObserver(resize).observe(canvas)
  resize()
  sync()
})()
