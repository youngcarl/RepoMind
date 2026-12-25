// Native scrolling is the timeline. No wheel capture, snap locks or cloned UI.
;(() => {
  const $ = (selector) => document.querySelector(selector)
  const all = (selector) => Array.from(document.querySelectorAll(selector))
  const root = document.documentElement
  const header = $('header'),
    hero = $('#home'),
    intro = $('.intro'),
    pause = $('#motion')
  const anchors = all('nav a[href^="#"]')
  const sections = anchors.map((a) => $(a.hash))
  const rail = $('.cascade'),
    cards = all('article'),
    journey = $('.journey'),
    steps = all('.journey a')
  const download = $('#download'),
    orbit = $('#orbit'),
    plane = $('#plane')
  const pathLength = orbit.getTotalLength()
  const band = $('.scroll-track')
  const query = $('#query')
  let paused = root.classList.contains('still'),
    scheduled = false,
    current = -1
  const unit = (n) => Math.min(Math.max(n, 0), 1)
  const ease = (n) => n * n * (3 - 2 * n)
  const progress = (a, b, v) => unit((v - a) / (b - a))
  function track() {
    scheduled = false
    const viewport = innerHeight
    const positions = sections.map((section) => section.getBoundingClientRect().top)
    const floor = root.scrollHeight - viewport,
      ratio = progress(0, Math.max(1, floor), scrollY)
    const mobile = innerWidth <= 740
    const leave = unit(-positions[0] / hero.offsetHeight)
    const top = rail.getBoundingClientRect().top
    const bounds = cards.map((c) => ({ y: top + c.offsetTop, h: c.offsetHeight }))
    const mid = viewport * 0.52
    const centers = bounds.map((b) => b.y + b.h * 0.5)
    const index = centers.reduce(
      (a, y, i) => (Math.abs(y - mid) < Math.abs(centers[a] - mid) ? i : a),
      0,
    )
    const story = progress(centers[0], centers[2], mid)
    const active =
      ratio > 0.995
        ? sections.length - 1
        : positions.reduce((idx, n, i) => (n < viewport * 0.34 ? i : idx), 0)
    // Hide the desktop header between the hero and the sticky version.
    header.classList.toggle('floating', leave >= 0.81)
    pause.classList.toggle('mini', leave >= 0.82)
    root.classList.toggle('away', leave >= 1)
    anchors.forEach((a, i) => a.classList.toggle('here', i === active))
    band.style.setProperty('--page', ratio)
    if (!paused) {
      intro.style.transform = 'translate3d(0,' + leave * (mobile ? 33 : 121) + 'px,0)'
      intro.style.opacity = 1 - ease(progress(0.12, 0.73, leave))
    } else {
      intro.style.transform = ''
      intro.style.opacity = ''
    }
    for (const [i, b] of bounds.entries())
      cards[i].classList.toggle('exposed', b.y < viewport * 0.67 && b.y + b.h > viewport * 0.2)
    if (current !== index) {
      current = index
      cards.forEach((card, i) => {
        card.toggleAttribute('data-read', index === i)
        if (index === i) steps[i].setAttribute('aria-current', 'step')
        else steps[i].removeAttribute('aria-current')
      })
    }
    rail.style.setProperty('--read', story)
    journey.style.setProperty('--complete', paused ? index / 2 : story)
    cards.forEach((card, i) => {
      if (paused) {
        card.style.transform = ''
        card.style.opacity = ''
        return
      }
      const { y, h } = bounds[i]
      // Let the reader see an undistorted card at rest. At both edges it
      // turns around its spine, reversing continuously on upward scroll.
      const start = ease(progress(0.36, 0.99, y / viewport))
      const end = ease(progress(0.42, -0.18, (y + h) / viewport))
      const strength = mobile ? 0.68 : 1
      const turn = (start - end) * strength
      const pitch = turn * -28,
        yaw = turn * (i % 2 ? -12 : 12),
        tilt = turn * (i % 2 ? 4 : -4)
      const x = turn * (i % 2 ? -22 : 24),
        dy = (start * 53 - end * 26) * strength
      const scale = 1 - (start * 0.105 + end * 0.09) * strength
      card.style.transform =
        turn === 0
          ? 'none'
          : 'perspective(1050px) translate3d(' +
            x +
            'px,' +
            dy +
            'px,0) rotateX(' +
            pitch +
            'deg) rotateY(' +
            yaw +
            'deg) rotateZ(' +
            tilt +
            'deg) scale(' +
            scale +
            ')'
      card.style.opacity = 1 - 0.45 * start - 0.38 * end
    })
    launch = progress(viewport, viewport * 0.28, positions.at(-1))
  }
  function requestTrack() {
    if (scheduled) return
    scheduled = true
    requestAnimationFrame(track)
  }
  // The paper plane banks along the dotted route. Scroll nudges it forward,
  // then time takes over so a stationary viewport still shows a full flight.
  let flightVisible = false,
    launch = 0,
    distance = 0,
    lastTime = 0,
    airFrame = 0,
    boost = 1
  function fly(time) {
    airFrame = 0
    const delta = Math.min(60, Math.max(0, time - lastTime))
    if (delta > 28 || paused) {
      lastTime = time
      if (!paused) distance = (distance + (delta * boost) / 14500) % 1
      const t = paused ? 0.806 : (distance + launch * 0.117) % 1
      const p = orbit.getPointAtLength(pathLength * t),
        next = orbit.getPointAtLength(Math.min(pathLength, pathLength * t + 1.5))
      const angle = (Math.atan2(next.y - p.y, next.x - p.x) * 180) / Math.PI
      plane.setAttribute(
        'transform',
        'translate(' +
          p.x +
          ' ' +
          p.y +
          ') rotate(' +
          angle +
          ') scale(' +
          (innerWidth < 740 ? 1.46 : 0.78) +
          ')',
      )
    }
    if (flightVisible && !paused && !document.hidden) airFrame = requestAnimationFrame(fly)
  }
  function sync() {
    cancelAnimationFrame(airFrame)
    lastTime = 0
    if (flightVisible && !document.hidden) fly(performance.now())
    else if (paused) fly(0)
  }
  const sectionsInView = new IntersectionObserver(
    (entries) => {
      for (const { target, isIntersecting } of entries) {
        target.classList.toggle('in-view', isIntersecting)
        if (target === download) {
          flightVisible = isIntersecting
          sync()
        }
        if (target === $('.questions')) {
          helpVisible = isIntersecting
          writeHint()
        }
      }
    },
    { threshold: 0, rootMargin: '0px 0px -4% 0px' },
  )
  all('.lead, .model-inner, .guide>div:first-child, #download').forEach((e) =>
    e.classList.add('choreograph'),
  )
  all('.tools,.choreograph,.questions,footer').forEach((e) => {
    Array.from(e.children).forEach((c, i) => c.style.setProperty('--order', i))
    sectionsInView.observe(e)
  })
  download.addEventListener('pointerenter', () => {
    boost = 1.75
  })
  download.addEventListener('pointerleave', () => {
    boost = 1
  })
  // All magnetic elements have a very short leash: hit targets remain stable.
  all('.pill,.github,.tools a,article').forEach((el) => {
    const card = el.matches('article')
    const follow = (e) => {
      if (paused || e.pointerType === 'touch') return
      const b = el.getBoundingClientRect()
      const u = unit((e.clientX - b.x) / b.width),
        v = unit((e.clientY - b.y) / b.height)
      if (card) {
        el.style.setProperty('--rx', (0.5 - v) * 12 + 'deg')
        el.style.setProperty('--ry', (u - 0.5) * 14 + 'deg')
        el.style.setProperty('--light-x', 100 * u + '%')
        el.style.setProperty('--light-y', 100 * v + '%')
      } else {
        el.style.setProperty('--mag-x', (u - 0.5) * 12 + 'px')
        el.style.setProperty('--mag-y', (v - 0.5) * 9 + 'px')
      }
    }
    const leave = () => {
      for (const n of ['--rx', '--ry', '--light-x', '--light-y', '--mag-x', '--mag-y'])
        el.style.removeProperty(n)
    }
    el.addEventListener('pointermove', follow, { passive: true })
    el.addEventListener('pointerleave', leave)
    document.addEventListener('repo:motion', leave)
  })
  let helpVisible = false,
    hintTimer,
    hintIndex = 0,
    count = 0,
    deleting = false
  const words = [
    ['怎么安装？', '密钥保存在哪里？', '怎么测试连接？'],
    ['How do I install?', 'Where does my key go?', 'Why test a listed model?'],
  ]
  function writeHint() {
    clearTimeout(hintTimer)
    const en = root.lang === 'en'
    if (!helpVisible || paused || document.hidden || query.value || document.activeElement === query) {
      query.placeholder = en ? 'Search for installation, keys or tests' : '搜一搜安装、密钥或测试'
      return
    }
    const word = words[Number(en)][hintIndex]
    count = Math.min(word.length, count + (deleting ? -1 : 1))
    query.placeholder = (en ? 'Try: ' : '试试：') + word.slice(0, count) + '▏'
    let delay = deleting ? 45 : en ? 72 : 126
    if (!count) {
      deleting = false
      hintIndex = (hintIndex + 1) % 3
      delay = 310
    }
    if (count === word.length) {
      deleting = true
      delay = 2100
    }
    hintTimer = setTimeout(writeHint, delay)
  }
  for (const event of ['input', 'focus', 'blur']) query.addEventListener(event, writeHint)
  document.addEventListener('repo:language', () => {
    count = 0
    deleting = false
    requestTrack()
  })
  // Native details continue to work without JS. The open state stays accurate
  // while the height eases between rows, including a quick second click.
  const actions = new Map()
  function finish(item) {
    const before = actions.get(item)
    if (!before) return
    actions.delete(item)
    before.cancel()
    item.style.overflow = ''
    item.open = before.want
  }
  $('#answers').addEventListener('click', (e) => {
    const label = e.target.closest('summary')
    if (!label || paused || !Element.prototype.animate) return
    e.preventDefault()
    const item = label.parentElement
    const from = item.offsetHeight
    finish(item)
    const want = !item.open
    item.open = want
    const to = item.offsetHeight
    item.open = true
    item.style.overflow = 'clip'
    const anim = item.animate([{ height: from + 'px' }, { height: to + 'px' }], {
      duration: 344,
      easing: 'cubic-bezier(.2,.8,.32,1)',
    })
    anim.want = want
    actions.set(item, anim)
    anim.onfinish = () => finish(item)
  })
  query.addEventListener('input', () => {
    for (const el of actions.keys()) finish(el)
  })
  document.addEventListener('repo:motion', (e) => {
    paused = e.detail
    for (const el of actions.keys()) finish(el)
    sync()
    requestTrack()
    writeHint()
  })
  document.addEventListener('visibilitychange', () => {
    sync()
    writeHint()
  })
  window.addEventListener('scroll', requestTrack, { passive: true })
  window.addEventListener('resize', requestTrack)
  new ResizeObserver(requestTrack).observe(document.body)
  track()
})()
