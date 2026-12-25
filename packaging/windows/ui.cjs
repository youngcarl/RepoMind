// Optional real-browser smoke test for an installed, isolated test instance.
const assert = require('node:assert/strict')
const path = require('node:path')
const qa = require('node:module').createRequire(path.resolve(__dirname, '../../qa/package.json'))
const { chromium } = qa('playwright-core')

async function run(base) {
  assert.match(base, /^http:\/\/127\.0\.0\.1:\d+$/)
  const browser = await chromium.launch({ channel: process.env.QA_BROWSER || 'chrome', headless: true })
  try {
    const page = await browser.newPage()
    page.setDefaultTimeout(9000)
    const errors = []
    await page.route('**/*', route => {
      if (new URL(route.request().url()).origin === base) return route.continue()
      errors.push('Non-local request')
      return route.abort()
    })
    page.on('pageerror', err => errors.push(err.name))
    const button = name => page.getByRole('button', { name, exact: true })
    await page.goto(base)
    await button('模型设置').click()
    const providers = page.locator('#model-provider')
    await providers.selectOption('deepseek')
    assert.deepEqual(await providers.locator('option').allTextContents(), [
      'OpenAI', 'DeepSeek', 'OpenRouter',
    ])
    await page.locator('#model-api-key').fill('offline-check-only')
    await page.locator('#model-id').fill('test-model')
    // Enable only updates the local process. Never run a model or request a provider list.
    await button('启用模型').click()
    await page.locator('#model-entry-state[data-enabled=true]').waitFor()
    await button('模型设置').click()
    await page.getByText('已启用 · DeepSeek / test-model', { exact: true }).waitFor()
    assert.equal(await page.locator('#model-api-key').inputValue(), '')
    await button('停用并清除').click()
    await button('确认停用并清除').click()
    await page.locator('#model-entry-state[data-enabled=false]').waitFor()
    assert.deepEqual(errors, [])
    console.log('Browser: providers, local enable, masked re-open, clear: OK')
  } finally {
    await browser.close()
  }
}

run(process.argv[2]).catch(err => {
  console.error(err)
  process.exitCode = 1
})
