import { expect, test } from '@playwright/test'
import { addressInput, clickControl, expectBottomAnchored, expectFullyInsideViewport, expectNoHorizontalOverflow, openDemo } from './helpers'

test.describe('Farside responsive and keyboard contract', () => {
  test('fits the configured phone, tablet, desktop, and 320px viewport', async ({ page }) => {
    await openDemo(page)
    await expectNoHorizontalOverflow(page)
    await expect(page.getByTestId('browser-demo')).toBeVisible()
    await expect(await addressInput(page)).toBeVisible()
  })

  test('keeps primary navigation reachable in portrait and landscape', async ({ page }) => {
    await openDemo(page)
    const navigation = page.getByRole('navigation', { name: /browser|primary/i }).first()
    await expect(navigation).toBeVisible()
    await expect(navigation).toContainText(/home|tabs|settings/i)
    await clickControl(page, 'settings-nav', /settings/i)
    await expect(page.getByTestId('settings-panel')).toBeVisible()
    await expectNoHorizontalOverflow(page)
  })

  test('supports keyboard focus and Enter navigation without hover-only controls', async ({ page }) => {
    await openDemo(page)
    const address = await addressInput(page)
    await address.focus()
    await expect(address).toBeFocused()
    await address.fill('status.farside.test')
    await page.keyboard.press('Enter')
    await expect(page.getByTestId('fixture-content')).toContainText(/status|session/i)

    await page.keyboard.press('Tab')
    const activeTag = await page.evaluate(() => document.activeElement?.tagName)
    expect(activeTag).toBeTruthy()
    await expect(page.locator(':focus-visible')).toBeVisible()
  })

  test('keeps address controls and primary navigation reachable in short mobile viewports', async ({ page }) => {
    await openDemo(page)
    const viewport = page.viewportSize()
    expect(viewport).not.toBeNull()
    if (!viewport || !(viewport.width <= 720 || (viewport.width <= 900 && viewport.height <= 450))) test.skip()

    const toolbar = page.locator('.browser-toolbar')
    const content = page.locator('.browser-content')
    const navigation = page.getByRole('navigation', { name: 'Browser navigation' })
    const address = await addressInput(page)
    const toolbarBox = await toolbar.boundingBox()
    const contentBox = await content.boundingBox()
    expect(toolbarBox).not.toBeNull()
    expect(contentBox).not.toBeNull()
    expect(toolbarBox!.y).toBeGreaterThanOrEqual(contentBox!.y + contentBox!.height - 1)
    await expectFullyInsideViewport(page, toolbar, 'browser address toolbar')
    await expectFullyInsideViewport(page, address, 'address field')
    await expectFullyInsideViewport(page, navigation, 'primary navigation')
    await expectBottomAnchored(page, navigation, 'primary navigation')
    await expectNoHorizontalOverflow(page)
  })

  test('labels touch, long-press, pinch, drag, clipboard, and native input limits', async ({ page }) => {
    await openDemo(page)
    await clickControl(page, 'settings-nav', /settings/i)
    const settings = page.getByTestId('settings-panel')
    await expect(settings).toContainText(/touch|long.?press|pinch|drag/i)
    await expect(settings).toContainText(/clipboard|native|unavailable|simulated/i)

    await page.getByTestId('touch-control').selectOption('simulated')
    await expect(page.getByTestId('touch-control')).toHaveValue('simulated')
    const address = await addressInput(page)
    await address.fill('docs.farside.test')
    await address.press('Enter')
    const surface = page.getByTestId('touch-surface')
    const bounds = await surface.boundingBox()
    expect(bounds).not.toBeNull()
    await surface.dispatchEvent('pointerdown', {
      pointerId: 7,
      pointerType: 'touch',
      clientX: bounds!.x + bounds!.width * 0.25,
      clientY: bounds!.y + bounds!.height * 0.75,
      isPrimary: true,
      button: 0,
      buttons: 1,
    })
    await expect(page.getByTestId('touch-feedback')).toContainText(/Local touch point: 25% across and 75% down/i)

    await clickControl(page, 'settings-nav', /settings/i)
    await page.getByTestId('touch-control').selectOption('unavailable')
    await expect(page.getByTestId('touch-control')).toHaveValue('unavailable')
    await address.fill('docs.farside.test')
    await address.press('Enter')
    const unavailableSurface = page.getByTestId('touch-surface')
    const unavailableBounds = await unavailableSurface.boundingBox()
    expect(unavailableBounds).not.toBeNull()
    await unavailableSurface.dispatchEvent('pointerdown', {
      pointerId: 8,
      pointerType: 'touch',
      clientX: unavailableBounds!.x + unavailableBounds!.width / 2,
      clientY: unavailableBounds!.y + unavailableBounds!.height / 2,
      isPrimary: true,
      button: 0,
      buttons: 1,
    })
    await expect(page.getByTestId('touch-feedback')).toHaveText('Touch simulation is unavailable.')
  })
})
