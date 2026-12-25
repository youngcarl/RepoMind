// Model setup illustration only. Provider selection and the setup copy belong to site.js.
;(() => {
  const panel = document.querySelector('#models .connect')
  if (!panel) return

  const route = panel.querySelector('.route')
  const stations = Array.from(route.querySelectorAll('div'))
  const choices = panel.querySelector('.choices')
  const providers = Array.from(choices.querySelectorAll('[data-provider]'))
  const labels = [
    ['请求模型列表', 'List models'],
    ['测试回复', 'Test reply'],
    ['准备启用', 'Ready'],
  ]
  const paths = [
    'M0 50 C70 -45 130 145 200 50',
    'M0 50 C70 145 130 -45 200 50',
    'M0 50 C60 12 140 12 200 50',
    'M0 50 C60 88 140 88 200 50',
    'M0 50 H200',
  ]

  route.querySelectorAll('i').forEach((wire) => {
    const tracks = paths.map((d) => '<path pathLength="100" d="' + d + '"/>').join('')
    wire.innerHTML =
      '<svg viewBox="0 0 200 100" preserveAspectRatio="none">' +
      '<g class="rm-track">' +
      tracks +
      '</g>' +
      '<g class="rm-signal">' +
      tracks +
      '</g></svg>'
  })
  // Keep step names in the accessibility tree but never announce automatic loops.
  route.removeAttribute('aria-hidden')
  stations.forEach((station) => {
    const caption = document.createElement('span')
    caption.className = 'rm-step'
    caption.innerHTML = '<b aria-hidden="true"></b><span></span>'
    station.append(caption)
  })
  stations[2].querySelector('svg').setAttribute('aria-hidden', 'true')
  const demo = document.createElement('div')
  demo.className = 'rm-demo'
  demo.innerHTML =
    '<span></span><button type="button">' +
    '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 4v6h6M4 10a8.5 8.5 0 1 1 .5 6"/></svg>' +
    '<span></span></button>'
  route.after(demo)
  const replay = demo.querySelector('button')
  panel.classList.add('rm-flow')

  let paused = document.documentElement.classList.contains('still')
  let inView = false
  let timer
  let step = 0

  function translate() {
    const en = document.documentElement.lang === 'en'
    stations.forEach((station, i) => {
      station.querySelector('.rm-step span').textContent = labels[i][Number(en)]
    })
    demo.firstChild.textContent = en ? 'Demo only · No API calls' : '接入演示 · 不发起请求'
    replay.lastChild.textContent = paused ? (en ? 'Next step' : '下一步') : en ? 'Replay' : '重播'
  }

  function show(i) {
    step = i
    stations.forEach((station, index) => {
      station.classList.toggle('rm-current', index === i)
      station.classList.toggle('rm-done', index < i)
      const label = station.querySelector('.rm-step')
      if (index === i) label.setAttribute('aria-current', 'step')
      else label.removeAttribute('aria-current')
    })
    clearTimeout(timer)
    if (panel.classList.contains('rm-running')) {
      timer = setTimeout(() => show((i + 1) % stations.length), 2400)
    }
  }

  function sync() {
    const running = inView && !paused && !document.hidden
    panel.classList.toggle('rm-running', running)
    if (!running) {
      for (const animation of panel.getAnimations({ subtree: true })) animation.cancel()
    }
    show(step)
  }

  function select() {
    const button = providers.find((el) => el.getAttribute('aria-pressed') === 'true')
    if (!button) return
    panel.dataset.rmProvider = button.dataset.provider
    choices.style.setProperty('--rm-x', button.offsetLeft + 'px')
    choices.style.setProperty('--rm-width', button.offsetWidth + 'px')
  }
  function restart() {
    show(0)
    if (panel.classList.contains('rm-running')) {
      stations[0].animate(
        [
          { transform: 'perspective(380px) rotateY(-78deg) translateX(-20px) scale(.83)' },
          { transform: 'perspective(380px) rotateY(9deg) translateY(-6px)', offset: 0.68 },
          { transform: 'perspective(380px) rotateY(0)' },
        ],
        { duration: 620, easing: 'cubic-bezier(.2,.75,.35,1)' },
      )
    }
  }

  document.querySelectorAll('[data-provider]').forEach((button) =>
    button.addEventListener('click', () => {
      select()
      restart()
    }),
  )
  replay.addEventListener('click', () => {
    if (paused) show((step + 1) % stations.length)
    else restart()
  })
  document.addEventListener('repo:motion', (event) => {
    paused = event.detail
    translate()
    sync()
  })
  document.addEventListener('visibilitychange', sync)
  const resize = new ResizeObserver(select)
  providers.forEach((button) => resize.observe(button))
  resize.observe(choices)
  translate()
  select()
  new IntersectionObserver(([entry]) => {
    inView = entry.isIntersecting
    sync()
  }).observe(route)
})()
