import { test } from '@playwright/test';
import { removeState, setState, useDashboard } from '../e2e/helpers/homeassistant';

const OUT = 'docs/screenshots';
const CARD = 'custom:sea-temperatures-card';
const TILE = 'custom:sea-temperatures-tile-card';
const BADGE = 'custom:sea-temperatures-badge';

/** Fixed readings: a picture changes only when the card does. One per bathing level. */
const PLACES = [
  { id: 'miami', name: 'Miami Beach', country: 'United States', base: 26.4, now: 27.3, average: 25.8 },
  { id: 'bondi', name: 'Bondi Beach', country: 'Australia', base: 21.6, now: 22.9, average: 22.3 },
  { id: 'corfu', name: 'Corfu', country: 'Greece', base: 19.8, now: 17.2, average: 17.3 },
  { id: 'sylt', name: 'Sylt', country: 'Germany', base: 9.1, now: 6.4, average: 6.9 },
];
const entity = (id: string) => `sensor.screenshot_${id}`;
const all = PLACES.map(({ id }) => entity(id));

function series(base: number, now: number): { labels: string[]; series: number[] } {
  const days = Array.from({ length: 30 }, (_, index) => index);
  return {
    labels: days.map((day) => new Date(Date.UTC(2026, 5, 1 + day)).toISOString().slice(0, 10)),
    series: days.map((day) => {
      const wave = Math.sin(day / 3) * 0.5 * Math.sin((day / 29) * Math.PI);
      // A last step of its own, so that the trend has something to show.
      const step = day === 29 ? 0 : Math.sign(base - now) * 0.4;
      return Math.round((base + ((now - base) * day) / 29 + wave + step) * 100) / 100;
    }),
  };
}

const grid = (...cards: object[]) => ({ type: 'sections', max_columns: 1, sections: [{ type: 'grid', cards }] });

/** One view per picture: what is on it, and the part of the page to keep. */
const SHOTS: { name: string; view: object; part?: string; open?: string }[] = [
  { name: 'card', view: grid({ type: CARD, places: all.slice(0, 2), show_country: true }), part: 'ha-card' },
  {
    name: 'card-bathing',
    view: grid({ type: CARD, places: all, show_bathing: true, show_chart: false, show_stats: false }),
    part: 'ha-card',
  },
  {
    name: 'card-narrow',
    view: grid({ type: CARD, places: [entity('corfu')], show_bathing: true, grid_options: { columns: 6 } }),
    part: 'ha-card',
  },
  { name: 'small-card', view: grid({ type: TILE, places: all }), part: 'ha-card' },
  {
    name: 'badges',
    view: { ...grid(), badges: all.slice(0, 3).map((place) => ({ type: BADGE, place })) },
    part: 'hui-view-badges .badges',
  },
  {
    name: 'dialog',
    view: grid({ type: TILE, places: all, card: { show_bathing: true } }),
    open: 'sea-temperatures-tile-card .row >> nth=1',
  },
];

let urlPath: string;

test.beforeAll(async () => {
  for (const { id, name, country, base, now, average } of PLACES) {
    const chart = series(base, now);
    await setState(entity(id), String(now), {
      friendly_name: name,
      unit_of_measurement: '°C',
      device_class: 'temperature',
      date: chart.labels.at(-1),
      yesterday: chart.series.at(-2),
      last_week: chart.series.at(-8),
      average_min: average - 1.6,
      average_max: average + 1.4,
      average_avg: average,
      charts: { last_thirty: chart },
      country,
    });
  }
  urlPath = await useDashboard('screenshots', { views: SHOTS.map(({ name, view }) => ({ title: name, ...view })) });
});

test.afterAll(async () => {
  for (const id of all) await removeState(id);
});

for (const colorScheme of ['light', 'dark'] as const) {
  SHOTS.forEach(({ name, part, open }, index) => {
    test(`${name} ${colorScheme}`, async ({ page }) => {
      await page.emulateMedia({ colorScheme });
      await page.setViewportSize({ width: 760, height: 700 });
      await page.goto(`/${urlPath}/${index}`);
      await page.getByText('Corfu').or(page.getByText('Miami Beach')).first().waitFor({ timeout: 60_000 });
      if (open) await page.locator(open).click();
      // Fonts, icons and the width the chart measures settle after the first paint.
      await page.waitForTimeout(1000);
      await page.mouse.move(0, 0);
      const path = `${OUT}/${name}-${colorScheme}.png`;
      if (part) await page.locator(part).first().screenshot({ path, animations: 'disabled' });
      // The dialog belongs over the dashboard, but without its tab bar.
      else await page.screenshot({ path, animations: 'disabled', clip: { x: 0, y: 58, width: 760, height: 540 } });
    });
  });
}
