import { expect, type Locator, type Page } from '@playwright/test'

export async function openDemo(page: Page) {
  await page.goto('/')
  await expect(page.getByTestId('browser-demo')).toBeVisible()
}

/** Prefer a stable hook, while retaining the accessible name as the contract. */
export async function control(
  page: Page,
  testId: string,
  role: 'button' | 'textbox' | 'link' | 'combobox' | 'checkbox' | 'region' = 'button',
  name?: string | RegExp,
): Promise<Locator> {
  const byId = page.getByTestId(testId)
  if (await byId.count()) return byId.first()
  if (role === 'region') return page.getByRole('region', name ? { name } : undefined).first()
  return page.getByRole(role, name ? { name } : undefined).first()
}

export async function clickControl(page: Page, testId: string, name: string | RegExp) {
  await (await control(page, testId, 'button', name)).click()
}

export async function addressInput(page: Page): Promise<Locator> {
  return control(page, 'address-input', 'textbox', /search|address/i)
}

export async function fixtureContent(page: Page): Promise<Locator> {
  return control(page, 'fixture-content', 'region', /fixture|page|viewport/i)
}

export async function expectNoHorizontalOverflow(page: Page) {
  const metrics = await page.evaluate(() => ({
    documentWidth: document.documentElement.scrollWidth,
    viewportWidth: window.innerWidth,
    bodyWidth: document.body.scrollWidth,
  }))
  expect(metrics.documentWidth, 'document should fit inside the viewport').toBeLessThanOrEqual(metrics.viewportWidth)
  expect(metrics.bodyWidth, 'body should fit inside the viewport').toBeLessThanOrEqual(metrics.viewportWidth)
}

export async function expectFullyInsideViewport(page: Page, locator: Locator, label: string) {
  const box = await locator.boundingBox()
  if (!box) throw new Error(`${label} did not render a measurable box`)
  const viewport = await page.evaluate(() => ({ width: window.innerWidth, height: window.innerHeight }))
  expect(box.x, `${label} should start inside the viewport`).toBeGreaterThanOrEqual(0)
  expect(box.y, `${label} should start inside the viewport`).toBeGreaterThanOrEqual(0)
  expect(box.x + box.width, `${label} should fit horizontally`).toBeLessThanOrEqual(viewport.width)
  expect(box.y + box.height, `${label} should fit vertically`).toBeLessThanOrEqual(viewport.height)
}

export async function expectBottomAnchored(page: Page, locator: Locator, label: string) {
  const box = await locator.boundingBox()
  if (!box) throw new Error(`${label} did not render a measurable box`)
  const viewportHeight = await page.evaluate(() => window.innerHeight)
  expect(Math.abs(box.y + box.height - viewportHeight), `${label} should stay anchored to the viewport bottom`).toBeLessThanOrEqual(2)
}

export const localFixtureAddresses = ['docs.farside.test', 'media.farside.test', 'status.farside.test']
