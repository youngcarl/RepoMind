// Frozen v1.1.63 control report: validate the visible counts, not only JSON.
const { chromium } = require('playwright-core')
const assert = require('node:assert/strict')
const { resolve } = require('node:path')
const { pathToFileURL } = require('node:url')

async function main() {
  const env = Object.fromEntries(Object.entries(process.env).filter(([k]) =>
    /^(PATH|HOME|USERPROFILE|WINDIR|SYSTEMROOT|TEMP|TMP|APPDATA|LOCALAPPDATA|SYSTEMDRIVE|LANG)$/i.test(k)))
  const browser = await chromium.launch({ env, channel: 'chrome', headless: true })
  try {
    const page = await browser.newPage({ offline: true })
    for (const width of [1280, 390]) {
      await page.setViewportSize({ width, height: 890 })
      await page.goto(pathToFileURL(resolve(process.argv[2])).href)
      assert.equal(await page.locator('article:visible').count(), 20)
      assert.deepEqual(await page.locator('strong').allTextContents(), ['0/20', '12/20', '35/100'])
      await page.locator('summary').click()
      assert.equal(await page.locator('article:visible').count(), 120)
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth))
      console.log('Calibration controls, counts and layout OK', width)
    }
  } finally {
    await browser.close()
  }
}

main().catch(error => {
  console.error(error)
  process.exitCode = 1
})
