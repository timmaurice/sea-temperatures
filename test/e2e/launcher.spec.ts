import type { Page } from '@playwright/test';
import { test, expect } from './fixtures/hass';
import { removeState, setState, useDashboard } from './helpers/homeassistant';

const ENTITY = 'sensor.e2e_launcher_sea_temperature';
let urlPath: string;

test.beforeAll(async () => {
  await setState(ENTITY, '22.5', {
    friendly_name: 'E2E Launcher Beach',
    unit_of_measurement: '°C',
    yesterday: 21.5,
    charts: { last_thirty: { labels: ['2026-09-09', '2026-09-10'], series: [21.5, 22.5] } },
  });
  urlPath = await useDashboard('launcher', {
    views: [
      {
        title: 'Sea',
        type: 'sections',
        badges: [{ type: 'custom:sea-temperatures-badge', place: ENTITY }],
        sections: [{ type: 'grid', cards: [{ type: 'custom:sea-temperatures-tile-card', places: [ENTITY] }] }],
      },
      { title: 'Elsewhere', cards: [{ type: 'markdown', content: 'nothing here' }] },
    ],
  });
});

test.afterAll(async () => {
  await removeState(ENTITY);
});

const opened = (page: Page, tag: string) => page.locator(`${tag} dialog[open]`);

test('the badge opens the full card, and Escape closes it', async ({ page, consoleErrors }) => {
  await page.goto(`/${urlPath}/0`);
  const badge = page.locator('sea-temperatures-badge .badge');
  await expect(badge).toContainText('E2E Launcher Beach', { timeout: 60_000 });
  await badge.click();
  const dialog = opened(page, 'sea-temperatures-badge');
  await expect(dialog.locator('.chart-line')).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(dialog).toHaveCount(0);
  await expect(badge).toBeFocused();
  expect(consoleErrors).toEqual([]);
});

test('a row is as high as a tile card, opens by keyboard and closes beside the card', async ({ page }) => {
  await page.goto(`/${urlPath}/0`);
  const row = page.locator('sea-temperatures-tile-card .row');
  await expect(row).toContainText('Refreshing', { timeout: 60_000 });
  expect((await page.locator('sea-temperatures-tile-card ha-card').boundingBox())!.height).toBe(56);
  // The disc: 36px like a tile's icon, tinted in the bathing colour.
  const disc = row.locator('.reading');
  expect((await disc.boundingBox())!.width).toBe(36);
  await expect(disc).not.toHaveCSS('background-color', 'rgba(0, 0, 0, 0)');
  await row.focus();
  await page.keyboard.press('Enter');
  const dialog = opened(page, 'sea-temperatures-tile-card');
  await expect(dialog.locator('.chart-line')).toBeVisible();
  await page.mouse.click(5, 300);
  await expect(dialog).toHaveCount(0);
});

test('makes way for more-info, and closes with the view', async ({ page }) => {
  await page.goto(`/${urlPath}/1`);
  await page.getByRole('tab', { name: 'Sea' }).click();
  const row = page.locator('sea-temperatures-tile-card .row');
  await row.click({ timeout: 60_000 });
  const dialog = opened(page, 'sea-temperatures-tile-card');
  await dialog.locator('.place-header').click();
  await expect(dialog).toHaveCount(0);
  await expect(page.locator('ha-more-info-dialog')).toHaveCount(1);
  await page.keyboard.press('Escape');

  await row.click();
  await expect(dialog).toBeVisible();
  await page.goBack();
  await expect(page.locator('sea-temperatures-tile-card')).toHaveCount(0);
  await page.goForward();
  await expect(row).toBeVisible();
  await expect(dialog).toHaveCount(0);
});
