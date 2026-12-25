// Run with: node qa/project.cjs [--pdf]. Requires an installed Google Chrome.
// The default run checks the in-memory PDF too; only --pdf writes a file.
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const { randomUUID } = require('node:crypto')
const { pathToFileURL } = require('node:url')
const { chromium } = require('playwright-core')

const root = fs.realpathSync(path.join(__dirname, '..'))
const sheet = path.join(root, 'docs', 'project.html')
const links = [
  ['离线验收报告', '../web/public/agentbench-openai.html'],
  ['检索实验', 'retrieval-eval.md'],
  ['简历与答辩', 'portfolio.md'],
]
const widths = [320, 375, 390, 412, 680, 720, 721, 768, 851, 1280]

function checkPdf(bytes) {
  // These checks target Chrome's print output, not arbitrary PDF inputs.
  const raw = bytes.toString('latin1')
  assert(raw.startsWith('%PDF-') && raw.trimEnd().endsWith('%%EOF'), 'PDF 不完整')
  assert.equal((raw.match(/\/Type\s*\/Page\b/g) || []).length, 1, '作品页必须只有一页')
  const box = raw.match(/\/MediaBox\s*\[\s*0\s+0\s+([\d.]+)\s+([\d.]+)\s*\]/)
  assert(box && Math.abs(Number(box[1]) - 595) < 2 && Math.abs(Number(box[2]) - 842) < 2, '不是纵向 A4')
  const text = raw.replaceAll('\0', '')
  assert(
    !/\/(URI|Annots|JavaScript|Launch|EmbeddedFile|Filespec)\b|file:\//i.test(text),
    'PDF 含链接或活动内容',
  )
  for (const value of [root, pathToFileURL(root).href, sheet]) {
    assert(
      !text.includes(value) && !raw.includes(Buffer.from(value).toString('latin1')),
      'PDF 含本地路径',
    )
  }
}

async function validate(page) {
  const start = pathToFileURL(sheet).href
  const report = new URL(links[0][1], start).href
  for (const source of [sheet, ...links.map(([, href]) => path.resolve(path.dirname(sheet), href))]) {
    assert(
      fs.statSync(source).isFile() && fs.realpathSync(source).startsWith(root + path.sep),
      '非本仓库文档',
    )
  }
  const loads = []
  const errors = []
  page.on('pageerror', () => errors.push('页面出错'))
  page.on('request', (request) => loads.push(request.url().split('#')[0]))
  await page.route('**/*', (route) => {
    const request = route.request()
    const local = [start, report].includes(request.url().split('#')[0])
    if (local && request.isNavigationRequest() && request.frame() === page.mainFrame())
      return route.continue()
    errors.push('非预期请求')
    return route.abort()
  })
  page.setDefaultTimeout(8000)
  await page.goto(start)
  assert.equal(
    await page
      .locator('script,embed,iframe,object,form,base,link,[src],[srcset],meta[http-equiv="refresh" i]')
      .count(),
    0,
  )
  const staticPage = await page.evaluate(() =>
    [...document.querySelectorAll('*')].every(
      (el) =>
        el.getAttributeNames().every((attr) => !/^on/i.test(attr)) &&
        !el.hasAttribute('xlink:href') &&
        (!el.hasAttribute('href') || el.matches('a')),
    ),
  )
  assert(staticPage, '作品页中含活动属性')
  const actual = await page
    .locator('a')
    .evaluateAll((nodes) => nodes.map((n) => [n.innerText.trim(), n.getAttribute('href')]))
  assert.deepEqual(actual, links, '作品页链接与本地清单不符')

  // Compare containment rather than font-dependent line counts or heights.
  const fits = () =>
    page.evaluate(() => {
      const main = document.querySelector('main')
      if (!main || document.documentElement.scrollWidth > innerWidth + 1) return false
      const sheet = main.getBoundingClientRect()
      return (
        sheet.width > 0 &&
        sheet.height > 0 &&
        [main, ...main.querySelectorAll('*')].every((el) => {
          const r = el.getBoundingClientRect()
          return !r.width || (r.left >= -1 && r.right <= innerWidth + 1 && r.bottom <= sheet.bottom + 1)
        })
      )
    })
  for (const width of widths) {
    await page.setViewportSize({ width, height: 1150 })
    assert(await fits(), '作品页在 ' + width + 'px 下溢出')
  }
  await page.emulateMedia({ media: 'print' })
  await page.setViewportSize({ width: 695, height: 1032 })
  assert(await fits(), '打印布局溢出')
  assert.equal(await page.locator('a:visible').count(), 0, '打印版仍有可见链接')
  const pdf = await page.pdf({
    preferCSSPageSize: true,
    printBackground: true,
    displayHeaderFooter: false,
  })
  checkPdf(pdf)

  await page.emulateMedia({ media: 'screen' })
  await page.setViewportSize({ width: 390, height: 790 })
  for (const [name] of links) {
    await page.keyboard.press('Tab')
    assert.equal(await page.locator(':focus').innerText(), name)
  }
  await page.keyboard.press('Shift+Tab')
  await page.keyboard.press('Shift+Tab')
  await page.keyboard.press('Enter')
  await page.waitForURL(report)
  const example = page.locator('a[href="#run-01-03"]')
  await example.press('Enter')
  const row = page.locator('tr#run-01-03:target')
  assert.match(await row.innerText(), /隐藏未通过/)
  assert(
    await row.evaluate((el) => {
      const box = el.getBoundingClientRect()
      return box.top < innerHeight && box.bottom > 0
    }),
    '未定位到第一题反例',
  )
  assert.deepEqual(errors, [])
  assert.deepEqual(loads, [start, report], '仅允许两个离线文件请求')
  return pdf
}

function publish(bytes) {
  const folder = path.join(root, 'release')
  fs.mkdirSync(folder, { recursive: true })
  assert.equal(fs.realpathSync(folder), folder, '输出目录不可重定向')
  const output = path.join(folder, 'RepoMind-project.pdf')
  const temp = output + '.' + randomUUID() + '.tmp'
  try {
    fs.writeFileSync(temp, bytes, { flag: 'wx' })
    fs.renameSync(temp, output)
  } finally {
    fs.rmSync(temp, { force: true })
  }
  console.log('已导出 release/RepoMind-project.pdf')
}

async function main() {
  const args = process.argv.slice(2)
  assert(
    args.length === 0 || (args.length === 1 && args[0] === '--pdf'),
    '用法：node qa/project.cjs [--pdf]',
  )
  const browser = await chromium.launch({
    channel: 'chrome',
    headless: true,
    args: [
      '--disable-background-networking',
      '--disable-sync',
      '--disable-component-update',
      '--host-resolver-rules=MAP * ~NOTFOUND',
    ],
  })
  let pdf
  try {
    const page = await browser.newPage({
      javaScriptEnabled: false,
      serviceWorkers: 'block',
      offline: true,
    })
    pdf = await validate(page)
  } finally {
    await browser.close()
  }
  if (args.length) publish(pdf)
  console.log('通过：10 种屏宽、单页 A4、无外部请求、键盘进入首题反例。')
}
main().catch((error) => {
  console.error(error)
  process.exitCode = 1
})
