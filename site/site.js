;(() => {
  const $ = (s) => document.querySelector(s)
  const all = (s) => Array.from(document.querySelectorAll(s))
  const root = document.documentElement
  const reduced = matchMedia('(prefers-reduced-motion: reduce)')
  const questions = [
    [
      '如何安装？要配置 Python 吗？',
      'Windows x64 用户从 GitHub Releases 下载安装程序，按提示安装后从开始菜单启动。浏览器会打开本机工作台。安装包已内置运行环境；保留控制窗口，退出时在窗口里关闭服务。',
      'How do I install? Do I need Python?',
      'Download the Windows x64 installer from GitHub Releases, run it and launch RepoMind from the Start menu. It opens the local workspace in your browser. The runtime is included. Keep the launcher window open while you work.',
    ],
    [
      '没准备 API 密钥，能体验吗？',
      '可以。网页演示可以直接评审案例。在本机工作台，选择内置仓库，打开「新建任务 → 示例回放」，就能运行一次固定提案，不需要调用模型。',
      'Can I try it without an API key?',
      'Yes. Review the interactive case in your browser, or choose the built-in repository and replay a sample task in the desktop workspace. Neither requires a model call.',
    ],
    [
      '为什么获取到了列表，还要测试连接？',
      '列表说明账号能看到这个模型，不代表有权限调用它。测试连接会向所选服务商发送一次简短的文本请求，不发送你的代码，可能计费。',
      'Why test a listed model?',
      'A visible model may not support chat or allow requests from your account. The test sends one small text request without repository content. Provider charges may apply.',
    ],
    [
      'API 密钥会保存到哪里？',
      '密钥只保存在本机服务进程的内存中。停用模型或退出服务后，下次使用需要重新输入。关闭浏览器标签页不会结束本机服务。',
      'Where does my key go?',
      'Your key stays in the local service’s memory and is sent to the selected provider for requests. Disabling the model or stopping the service clears it. Closing a browser tab does not stop the service.',
    ],
    [
      '会把整个仓库发送给模型吗？',
      '在线任务会在提交前显示外发范围，请检查需求、候选路径和代码片段，再授权发送。测试连接和获取模型列表均不发送仓库内容。',
      'Does the model receive my entire repository?',
      'Review the proposed request scope, candidate paths and code excerpts before confirming a task. Fetching models and testing a connection do not send repository content.',
    ],
    [
      '补丁会自动合并吗？',
      '不会。RepoMind 在仓库快照上工作。评审者核对源码、差异和测试证据，通过后再下载变更包，原工作树不会被改写。',
      'Will it merge changes automatically?',
      'No. RepoMind works on a snapshot. Inspect the proposed changes, review the evidence, then download the approved bundle. Your original working tree stays untouched.',
    ],
  ]
  const providers = [
    [
      'OpenAI',
      '使用 OpenAI API 密钥获取账号可见的模型，选择一个支持对话的模型，再测试连接。',
      'Use your OpenAI API key to fetch available models. Choose a chat model and test the connection.',
    ],
    [
      'DeepSeek',
      '选择 DeepSeek，填写对应的 API 密钥。可以直接输入模型 ID，也可以从列表中选择。',
      'Choose DeepSeek and enter the matching API key. Type a model ID or select one from the list.',
    ],
    [
      'OpenRouter',
      '填写 OpenRouter 密钥，使用包含提供方前缀的完整模型 ID。切换服务商需要重新填写密钥。',
      'Enter your OpenRouter key and the full model ID, including its provider prefix. Changing providers requires a new key.',
    ],
  ]
  let en = false,
    choice = 0,
    paused = reduced.matches
  if (location.pathname.startsWith('/repomind/site/')) {
    all('.demo-link').forEach((el) => el.setAttribute('href', '/repomind/'))
  }
  function faq() {
    const q = $('#query').value.trim().toLowerCase()
    const list = $('#answers')
    list.replaceChildren()
    questions.forEach((pair) => {
      const [title, body] = pair.slice(en ? 2 : 0)
      if (![title, body].join(' ').toLowerCase().includes(q)) return
      const item = document.createElement('details')
      const label = document.createElement('summary'),
        para = document.createElement('p')
      label.textContent = title
      para.textContent = body
      item.append(label, para)
      list.append(item)
    })
    const n = list.childElementCount
    $('#hits').textContent = !q
      ? ''
      : n
        ? en
          ? n + ' results'
          : '找到 ' + n + ' 条解答'
        : en
          ? 'No matches. Try “API” or “install”.'
          : '还没有匹配的解答，试试「密钥」或「安装」。'
  }
  $('#query').addEventListener('input', faq)
  function select(i) {
    choice = i
    all('.choices button').forEach((b) =>
      b.setAttribute('aria-pressed', String(Number(b.dataset.provider) === i)),
    )
    const data = providers[i]
    $('#providerTitle').textContent = data[0]
    $('#providerCopy').textContent = data[en ? 2 : 1]
    $('#modelIcon').src = 'icons/' + data[0].toLowerCase() + '.svg'
    if (!paused)
      for (const s of ['#modelIcon', '.connect-info']) {
        $(s).animate(
          [
            { opacity: 0.15, transform: 'translateY(8px)' },
            { opacity: 1, transform: 'none' },
          ],
          { duration: 360, easing: 'cubic-bezier(.2,.8,.2,1)' },
        )
      }
  }
  all('[data-provider]').forEach((b) =>
    b.addEventListener('click', () => select(Number(b.dataset.provider))),
  )
  const cards = all('.cascade article')
  let waiting = false
  function reveal() {
    waiting = false
    const vh = innerHeight
    for (const card of cards) {
      const d = card.offsetTop + card.offsetParent.getBoundingClientRect().top
      const f = paused ? 0 : Math.max(0, Math.min(1, (d / vh - 0.43) / 0.62))
      const t = f * f * (3 - 2 * f)
      card.style.transform =
        t > 0
          ? 'perspective(1150px) translateY(' +
            t * 65 +
            'px) rotateX(' +
            t * 29 +
            'deg) rotateY(' +
            t * 9 +
            'deg) rotateZ(-' +
            t * 4 +
            'deg) scale(' +
            (1 - t * 0.13) +
            ')'
          : 'none'
      card.style.opacity = 1 - 0.66 * t
    }
  }
  function schedule() {
    if (!waiting) {
      requestAnimationFrame(reveal)
      waiting = true
    }
  }
  window.addEventListener('scroll', schedule, { passive: true })
  window.addEventListener('resize', schedule)
  function motion() {
    root.classList.toggle('still', paused)
    root.classList.toggle('resumed', !paused)
    $('#motion').setAttribute('aria-pressed', String(paused))
    $('#motion use').setAttribute('href', paused ? '#play' : '#pause')
    $('#motion span').textContent = en
      ? paused
        ? 'Resume motion'
        : 'Pause motion'
      : paused
        ? '播放动效'
        : '暂停动效'
    if (paused) for (const a of document.getAnimations()) a.cancel()
    document.dispatchEvent(new CustomEvent('repo:motion', { detail: paused }))
    schedule()
  }
  $('#motion').onclick = () => {
    paused = !paused
    motion()
  }
  reduced.addEventListener('change', (e) => {
    paused = e.matches
    motion()
  })
  function language() {
    root.lang = en ? 'en' : 'zh-CN'
    $('#lang').textContent = en ? '简中' : 'EN'
    all('[data-en]').forEach((el) => {
      if (!el.hasAttribute('data-zh')) el.dataset.zh = el.textContent
      el.textContent = en ? el.dataset.en : el.dataset.zh
    })
    $('#query').placeholder = en ? 'Search for installation, keys or tests' : '搜一搜安装、密钥或测试'
    $('#query').setAttribute('aria-label', en ? 'Search help' : '搜索帮助')
    $('#query').value = ''
    motion()
    select(choice)
    faq()
  }
  $('#lang').onclick = () => {
    en = !en
    language()
  }
  function nav(open) {
    $('#menu').setAttribute('aria-expanded', String(open))
    $('#nav').classList.toggle('open', open)
  }
  $('#menu').onclick = () => nav(!$('#nav').classList.contains('open'))
  document.addEventListener('click', (e) => {
    if (!e.target.closest('#menu')) nav(false)
  })
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') nav(false)
  })
  const modal = $('#lightbox')
  all('.zoom').forEach(
    (b) =>
      (b.onclick = () => {
        const img = b.querySelector('img')
        $('#lightbox img').src = img.src
        $('#lightbox img').alt = img.alt
        modal.showModal()
      }),
  )
  modal.onclick = () => modal.close()
  language()
})()
