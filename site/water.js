// A rotating orthographic projection of three glass tiles. Only the noise
// lattice is baked: the two-dimensional flow and specular crests evolve.
;(() => {
  const canvas = document.querySelector('#glass')
  const hero = document.querySelector('#home')
  const ctx = canvas.getContext('2d')
  if (!ctx) return
  const { sin, cos, floor, min, max, abs, exp } = Math
  const clamp = (v) => min(1, max(0, v))
  const smooth = (v) => v * v * (3 - 2 * v)
  const blend = (a, b, t) => a + (b - a) * t
  const makeCanvas = () => document.createElement('canvas')
  const mirror = makeCanvas()
  const scene = mirror.getContext('2d')
  let seed = 3291
  const random = Float32Array.from({ length: 65536 }, () => {
    seed = (1664525 * seed + 1013904223) >>> 0
    return seed / 4294967296 - 0.5
  })
  // Seamless torus. Filtering the low octaves once keeps the hot loop to
  // bilinear lookups even when the projected glass fills a retina screen.
  const field = new Float32Array(65536)
  function sample(map, x, y) {
    const a = floor(x),
      b = floor(y)
    const i = a & 255,
      j = (a + 1) & 255
    const k = (b & 255) << 8,
      l = ((b + 1) & 255) << 8
    const f = x - a
    return blend(blend(map[k + i], map[k + j], f), blend(map[l + i], map[l + j], f), y - b)
  }
  for (let scale = 32, weight = 1; scale >= 2; scale /= 2, weight *= 0.46) {
    for (let y = 0; y < 256; y++) {
      const a = y - (y % scale),
        b = (a + scale) & 255,
        v = smooth((y - a) / scale)
      for (let x = 0; x < 256; x++) {
        const i = x - (x % scale),
          j = (i + scale) & 255,
          u = smooth((x - i) / scale)
        const top = blend(random[a * 256 + i], random[a * 256 + j], u)
        const bottom = blend(random[b * 256 + i], random[b * 256 + j], u)
        field[y * 256 + x] += weight * blend(top, bottom, v)
      }
    }
  }
  const palettes = [
    ['03144d', '04268e', '0053da', '0094fa', '49d5ff', 'e7fbff'],
    ['003b51', '006569', '009786', '14c9af', '85f6d9', 'effffc'],
    ['9a350c', 'dc610e', 'ff9335', 'ffbe68', 'ffe19a', 'ffffed'],
  ]
  const rims = [
    ['#00309a', '#68daff', '#073fb9', '#9fefff', '#0866ed'],
    ['#004653', '#b2ffff', '#007975', '#eafff7', '#0ca08d'],
    ['#b04e15', '#fffbdb', '#e37728', '#fffde5', '#ffac42'],
  ]
  const inks = palettes.map((list) => {
    const colors = list.map((hex) => [0, 2, 4].map((i) => parseInt(hex.slice(i, i + 2), 16)))
    const lut = new Uint8ClampedArray(256 * 4)
    for (let n = 0; n < 256; n++) {
      const v = (n * 4.999) / 255,
        j = floor(v)
      for (let k = 0; k < 3; k++) lut[n * 4 + k] = blend(colors[j][k], colors[j + 1][k], v - j)
    }
    return lut
  })
  const skin = makeCanvas(),
    surface = skin.getContext('2d')
  let pixels
  function liquid(layer, time) {
    const w = skin.width,
      h = skin.height,
      data = pixels.data,
      lut = inks[layer]
    const t = time * (layer === 1 ? -1 : 1)
    const dx = 6 * sin(0.52 * t + layer) + px * 7
    const dy = 5 * cos(0.44 * t) + py * 4
    for (let y = 0; y < h; y++) {
      const v = y / h,
        q = v * 81 + 78 * layer
      const start = max(0, floor((abs(v - 0.5) - 0.1) * w))
      for (let x = start; x < w - start; x++) {
        const p = (x * 145) / w + 61 * layer
        const a = sample(field, p * 0.78 + t * 4, q * 0.86 + dy)
        const b = sample(field, p * 0.62 + 97 + dx, q * 0.9 - t * 4 + a * 29)
        const u = p + 45 * a + 14 * b - t * 4
        const z = q + 36 * b - 16 * a + dx
        const wave = sample(field, u, z) + sample(field, u * 1.6 + 19, z * 1.45 + t * 4) * 0.31
        const f = wave * 2.2 + a * 0.42 + b * 0.31
        const dist = abs(f - floor(f) - 0.56)
        const glare = 0.78 / (1 + 520 * dist * dist)
        const shade = clamp(
          0.49 +
            0.93 * wave +
            0.24 * a +
            0.18 * b +
            0.17 * (0.5 - v) +
            (layer === 2 ? 0.1 : 0) +
            0.1 / (1 + 32 * dist * dist),
        )
        const index = floor(255 * shade) * 4,
          i = (y * w + x) * 4
        data[i] = blend(lut[index], 255, glare)
        data[i + 1] = blend(lut[index + 1], 255, glare)
        data[i + 2] = blend(lut[index + 2], 255, glare)
        data[i + 3] = 255
      }
    }
    surface.putImageData(pixels, 0, 0)
  }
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
  function plane(i, x, y, radius, height, yaw, t) {
    // Turn about the vertical world axis *before* flattening the view.
    const c = cos(yaw),
      s = sin(yaw)
    const projection = new DOMMatrix([c, (s * height) / radius, (-s * radius) / height, c, 0, 0])
    const shape = new Path2D()
    shape.addPath(path(radius, height), projection)
    const thick = radius * 0.038
    const rim = scene.createLinearGradient(-radius, 0, radius, 0)
    const front = 0.5 - 0.5 * s
    ;[0, 0.08, 0.15, 0.29, 0.35, 0.47, 0.5, 0.54, 0.67, 0.8, 0.89, 0.98, 1].forEach((u, k) => {
      const offset = u < 0.5 ? u * 2 * front : front + (u - 0.5) * 2 * (1 - front)
      rim.addColorStop(offset, rims[i][[0, 1, 2, 3, 4, 0, 1, 2, 4, 3, 4, 1, 0][k]])
    })
    scene.save()
    scene.translate(x, y)
    scene.fillStyle = rim
    scene.save()
    scene.translate(0, thick)
    scene.shadowColor = ['#0648a966', '#003f4b80', '#8c481c59'][i]
    scene.shadowBlur = radius * 0.064
    scene.shadowOffsetY = radius * 0.04
    scene.fill(shape)
    scene.restore()
    for (let k = thick - 1; k > 0; k -= 2) {
      scene.save()
      scene.translate(0, k)
      scene.fill(shape)
      scene.restore()
    }
    scene.save()
    scene.clip(shape)
    liquid(i, t)
    scene.save()
    scene.transform(projection.a, projection.b, projection.c, projection.d, 0, 0)
    scene.drawImage(skin, -radius, -height * 1.08, radius * 2, height * 2.16)
    scene.restore()
    const depth = scene.createLinearGradient(0, -height, 0, height)
    depth.addColorStop(0, '#ffffff94')
    depth.addColorStop(0.26, '#ffffff12')
    depth.addColorStop(0.72, '#ffffff00')
    depth.addColorStop(0.96, '#ffffff6c')
    depth.addColorStop(1, '#ffffffed')
    scene.fillStyle = depth
    scene.fill(shape)
    // A narrow softbox reflection and its bright core track the viewer.
    const glint = radius * (0.58 * sin(t * 0.87 + i * 1.69) + px * 0.39)
    const glow = scene.createLinearGradient(
      glint - radius * 0.39,
      -height,
      glint + radius * 0.39,
      height,
    )
    ;[
      [0, 0],
      [0.3, 0.1],
      [0.4, 0.32],
      [0.42, 0.04],
      [0.5, 0.48],
      [0.78, 0],
      [1, 0],
    ].forEach(([u, v]) => glow.addColorStop(u, 'rgba(255,255,255,' + v + ')'))
    scene.fillStyle = glow
    scene.fill(shape)
    scene.save()
    scene.translate(glint, height * (py * 0.41 + 0.23 * cos(t * 1.1 + i)))
    scene.scale(1, 0.32)
    const spot = scene.createRadialGradient(0, 0, 0, 0, 0, radius * 0.27)
    spot.addColorStop(0, '#ffffffff')
    spot.addColorStop(0.19, '#ffffffc0')
    spot.addColorStop(1, '#ffffff00')
    scene.fillStyle = spot
    scene.fillRect(-radius, -radius, radius * 2, radius * 2)
    scene.restore()
    scene.lineWidth = radius * 0.044
    scene.strokeStyle = '#ffffff62'
    scene.stroke(shape)
    scene.restore()
    scene.strokeStyle = '#fffffff2'
    scene.lineWidth = max(radius * 0.009, 1.3)
    scene.stroke(shape)
    scene.restore()
  }
  let w, h, r, depth, spread, level, cx
  let paused = matchMedia('(prefers-reduced-motion: reduce)').matches
  let clock = paused ? 2 : 0,
    prev = 0,
    frame = 0,
    visible = true
  let tx = 0,
    ty = 0,
    px = 0,
    py = 0,
    pulse = -4,
    exit = 0,
    scrollTarget = 0
  function scroll() {
    const box = canvas.getBoundingClientRect()
    scrollTarget = smooth(clamp(-box.top / (box.height * 0.64)))
  }
  function resize() {
    const box = canvas.getBoundingClientRect()
    if (!box.width || !box.height) return
    const d = min(window.devicePixelRatio || 1, 1.6, 1450 / box.width)
    w = canvas.width = mirror.width = Math.round(box.width * d)
    h = canvas.height = mirror.height = Math.round(box.height * d)
    const compact = matchMedia('(max-width:740px)').matches
    cx = w * 0.5
    r = min(w * (compact ? 0.421 : 0.357), h * 0.462)
    depth = r * 0.288
    spread = min(r * 0.369, h * 0.15)
    level = h * (compact ? 0.406 : 0.428)
    skin.width = compact ? 284 : 412
    skin.height = compact ? 100 : 142
    pixels = surface.createImageData(skin.width, skin.height)
    scroll()
    render()
  }
  function render() {
    if (!r) return
    ctx.clearRect(0, 0, w, h)
    scene.clearRect(0, 0, w, h)
    const t = clock,
      dt = t - pulse
    const lift = dt < 1.5 ? 1.45 * sin(8.5 * dt) * exp(-3 * dt) : 0
    const sea = level + spread + depth + r * 0.087
    const shade = ctx.createRadialGradient(cx, sea, 0, cx, sea, r * 0.98)
    shade.addColorStop(0, '#0643886a')
    shade.addColorStop(1, '#0872eb00')
    ctx.save()
    ctx.translate(0, sea * 0.86)
    ctx.scale(1, 0.14)
    ctx.fillStyle = shade
    ctx.fillRect(0, sea - r, w, r * 2)
    ctx.restore()
    for (let i = 0; i < 3; i++) {
      const phase = t * 1.09 + i * 0.57
      const start = clamp((t - i * 0.15) / 1.12) - 1
      const reveal = 1 + start * start * (2.73 * start + 1.73)
      const yaw =
        0.071 * sin(phase * 0.8) -
        px * (0.31 + i * 0.025) +
        (1 - reveal) * (0.46 - i * 0.1) +
        exit * 0.73 +
        lift * (i - 1) * 0.12
      const scale = (0.84 + 0.16 * reveal) * (1 - exit * 0.09)
      const x = cx + r * (0.013 * cos(phase) + px * 0.028 * i)
      const y =
        level +
        spread *
          ((1 - i) * (0.18 + 0.82 * reveal) * (1 - exit * 0.77) +
            0.91 * (1 - reveal) -
            0.24 * i * lift +
            exit * 0.29) +
        r * (0.019 * sin(phase) + py * 0.019 * i)
      const pitch = 1 + 0.14 * py + 0.044 * cos(phase) + exit * 0.49
      plane(i, x, y, r * scale, depth * pitch * scale, yaw, t)
    }
    ctx.drawImage(mirror, 0, 0)
    // Short, coherent wavelets close to the waterline, increasing with range.
    const row = max(1, Math.round(h / 410))
    for (let y = Math.ceil(sea); y < h; y += row) {
      const f = (y - sea) / (h - sea)
      const n = sample(random, y * 0.15, t * 1.37)
      const a = sample(random, y * 0.47 + 21, t * 1.8)
      const dx = r * (0.055 * sin(y * 0.13 + t) + n * 0.24 + a * 0.11) * (0.13 + 1.4 * f)
      const sy = sea - 1 - (y - sea) * 2.18 + (n * 26 + a * 12 - 5 * cos(y * 0.21 - t * 1.5)) * (0.4 + f)
      if (sy < 0 || sy >= sea - row) continue
      ctx.globalAlpha = (0.72 + 0.29 * a) * (1 - f * f) * (0.9 + 0.1 * sin(y * 0.7))
      ctx.drawImage(mirror, 0, sy, w, row * 1.8, dx, y, w, row)
    }
    ctx.globalAlpha = 1
  }
  function tick(now) {
    if (now - prev >= 31) {
      const dt = min(0.08, (now - prev) / 1000)
      clock += dt
      px = blend(px, tx, 1 - exp(-8 * dt))
      py = blend(py, ty, 1 - exp(-8 * dt))
      exit = blend(exit, scrollTarget, 1 - exp(-12 * dt))
      prev = now
      render()
    }
    frame = requestAnimationFrame(tick)
  }
  function sync() {
    cancelAnimationFrame(frame)
    if (visible && !paused && !document.hidden) {
      prev = performance.now()
      scroll()
      frame = requestAnimationFrame(tick)
    }
  }
  function aim(e) {
    if (paused || !r) return false
    const b = canvas.getBoundingClientRect()
    const x = (((e.clientX - b.left) * w) / b.width - cx) / r
    const y = (((e.clientY - b.top) * h) / b.height - level) / r
    const influence = 1 - smooth(clamp((max(abs(x), abs(y)) - 1) / 0.87))
    tx = (2 * clamp(0.5 + x * 0.69) - 1) * influence
    ty = (2 * clamp(0.5 + y * 0.84) - 1) * influence
    return abs(x) < 1 && abs(y) < 0.75
  }
  function reset() {
    tx = ty = 0
  }
  hero.addEventListener('pointermove', (e) => {
    if (e.pointerType !== 'touch') aim(e)
  })
  hero.addEventListener('pointerdown', (e) => {
    if (e.button === 0 && !e.target.closest('a, button') && aim(e)) pulse = clock
  })
  hero.addEventListener('pointerup', (e) => {
    if (e.pointerType === 'touch') reset()
  })
  hero.addEventListener('pointerleave', reset)
  hero.addEventListener('pointercancel', reset)
  window.addEventListener('scroll', scroll, { passive: true })
  document.addEventListener('visibilitychange', sync)
  document.addEventListener('repo:motion', (e) => {
    paused = e.detail
    if (paused && clock < 1.42) {
      clock = 1.42
      render()
    }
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
