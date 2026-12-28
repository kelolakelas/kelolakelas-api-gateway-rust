// Run against the loopback fixture. Playwright is supplied by the test environment.
const assert = require('node:assert/strict')
const { chromium } = require('playwright')
const [classId, studentId, scheduleId] = process.argv.slice(2)
const origin = 'http://127.0.0.1:18300'

async function smoke() {
  const browser = await chromium.launch({ executablePath: process.env.KEL_CHROMIUM })
  try {
    const page = await browser.newPage()
    page.setDefaultTimeout(20000)
    await page.route('**/*', route => {
      const host = new URL(route.request().url()).hostname
      return host === '127.0.0.1' ? route.continue() : route.abort()
    })
    await page.goto(origin + '/login')
    await page.locator('input[name=email]').fill('parent@example.test')
    await page.locator('input[name=password]').fill('Synthetic-fixture-123')
    await page.locator('button[type=submit]').click()
    await page.waitForURL(url => url.pathname !== '/login')
    console.log('Login OK')
    await page.goto(origin + '/kelas')
    await page.locator('a[href="/kelas/' + classId + '"]').first().click()
    await page.locator('#enrollment-student').selectOption(studentId)
    await page.locator('#enrollment-schedule').selectOption(scheduleId)
    await page.locator('input[name=payment_method][value=VA]').check()
    await page.getByRole('button', { name: 'Lanjut ke pembayaran' }).click()
    await page.getByText(/fixture-va/).first().waitFor()
    console.log('Catalog and checkout OK')
    return { browser, page }
  } catch (error) {
    await browser.close()
    throw error
  }
}

smoke().then(async ({ browser, page }) => {
  try {
    const input = require('node:readline').createInterface({ input: process.stdin })
    for await (const line of input) {
      assert.equal(line, 'paid')
      await page.goto(origin + '/dashboard/parent/enrollments')
      await page.getByText(/Enrollment active/).first().waitFor()
      await page.goto(origin + '/dashboard/parent/chat')
      await page.getByText(/Fixture notification/).first().waitFor()
      console.log('Active enrollment and chat OK')
      input.close()
      break
    }
  } finally {
    await browser.close()
  }
}).catch(error => {
  console.error(error)
  process.exitCode = 1
})
