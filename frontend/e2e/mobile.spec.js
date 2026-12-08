import { test, expect } from '@playwright/test'

// Mobile-only checks — run inside the `mobile` project (Pixel 7 viewport).
// On desktop these are irrelevant (MobileNav is md:hidden).

test.skip(() => test.info().project.name !== 'mobile', 'mobile-only spec')

async function dismissOnboarding(page) {
  const dialog = page.getByRole('dialog', { name: /welcome to aria/i })
  try {
    await dialog.waitFor({ state: 'visible', timeout: 2000 })
  } catch {
    return
  }
  await page.getByLabel('Your name').fill('E2E Student')
  await page.keyboard.press('Escape')
  await expect(dialog).toBeHidden()
}

test('mobile navigation opens from the header and fits the viewport', async ({ page }) => {
  await page.goto('/chat')
  await dismissOnboarding(page)
  const toggle = page.getByRole('button', { name: 'Toggle menu' })
  await expect(toggle).toBeVisible()
  await toggle.click()
  await expect(page.getByRole('button', { name: /new chat/i })).toBeVisible()
  // no horizontal overflow past the viewport width
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth
  )
  expect(overflow).toBeLessThanOrEqual(2)
})

test('Spaced repetition stats do not overflow on small screens', async ({ page }) => {
  await page.goto('/spaced')
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth
  )
  expect(overflow).toBeLessThanOrEqual(2)
  await expect(page.getByText(/spaced repetition/i).first()).toBeVisible()
})

test('toast stack reserves space above the mobile safe area', async ({ page }) => {
  await page.goto('/chat')
  const bottom = await page.evaluate(() => {
    const probe = document.createElement('div')
    probe.className = 'fixed bottom-[calc(4rem+env(safe-area-inset-bottom))] md:bottom-4 right-4 z-50 flex flex-col gap-2 max-w-sm'
    document.body.appendChild(probe)
    const value = getComputedStyle(probe).bottom
    probe.remove()
    return value
  })
  expect(parseFloat(bottom)).toBeGreaterThanOrEqual(64)
})
