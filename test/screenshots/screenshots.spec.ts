import { test, type Page } from '@playwright/test';
import { removeState, setState, useDashboard } from '../e2e/helpers/homeassistant';

const OUT = 'docs/screenshots';
const CARD = 'custom:sea-temperatures-card';
const TILE = 'custom:sea-temperatures-tile-card';
const BADGE = 'custom:sea-temperatures-badge';

interface Demo {
  id: string;
  name: string;
  country: string;
  /** Low, mean and high of the day in the last 10 years. */
  average: [number, number, number];
  air: number;
  /** Height, where from, speed and where to. */
  sea?: [number, number, number, number];
  series: number[];
}

/**
 * Real readings of 30 days up to the end of December 2026, from NOAA and Alplakes. Fixed, so that a picture changes only
 * when the card does. One place per bathing level, and one with ice.
 */
const PLACES: Demo[] = [
  {
    id: 'miami',
    name: 'Miami Beach',
    country: 'United States',
    average: [25.25, 25.78, 27.1],
    air: 15.1,
    sea: [0.54, 48, 0.6, 342],
    series: [
      26.92, 26.59, 25.9, 26.72, 26.66, 26.5, 26.57, 26.4, 26.35, 26.61, 26.52, 26.84, 27.19, 27.22, 27.18, 26.98,
      27.01, 26.76, 26.72, 26.75, 25.68, 25.9, 25.77, 26.11, 25.72, 25.77, 25.19, 25.4, 25.83, 25.68,
    ],
  },
  {
    id: 'bondi',
    name: 'Bondi Beach',
    country: 'Australia',
    average: [21.44, 22.32, 24.39],
    air: 19.0,
    sea: [1.14, 102, 0.8, 27],
    series: [
      21.61, 21.88, 21.57, 21.43, 21.57, 21.66, 21.89, 21.86, 21.98, 22.85, 22.71, 21.84, 21.76, 21.6, 22.09, 22.53,
      22.76, 23.24, 23, 22.31, 23.76, 23.76, 22.92, 22.64, 22.3, 22.48, 22.36, 22.37, 23.16, 23.36,
    ],
  },
  {
    id: 'barcelona',
    name: 'Barcelona',
    country: 'Spain',
    average: [14.18, 15.04, 15.81],
    air: 16.0,
    sea: [0.36, 68, 0.2, 90],
    series: [
      17.82, 17.65, 17.66, 17.66, 17.47, 17.28, 17.19, 17.01, 16.9, 16.77, 16.53, 16.34, 16.22, 16.12, 15.79, 15.69,
      15.59, 15.64, 15.69, 15.66, 15.73, 15.58, 15.68, 15.63, 15.43, 15.27, 15.36, 15.27, 16.34, 15.57,
    ],
  },
  {
    id: 'sylt',
    name: 'Sylt',
    country: 'Germany',
    average: [4.31, 5.67, 7.53],
    air: 8.5,
    sea: [1.88, 256, 1, 22],
    series: [
      4.54, 4.18, 4.7, 3.36, 3.76, 3.03, 4.2, 3.33, 3.25, 4, 3.61, 2.85, 4.47, 4.02, 4.32, 4.23, 4.83, 3.28, 3.25, 3.45,
      4.53, 4.28, 4.63, 4.35, 5.16, 4.74, 4.83, 4.68, 4.4, 5.21,
    ],
  },
  {
    id: 'moritz',
    name: 'Lake St. Moritz',
    country: 'Switzerland',
    average: [0.58, 0.93, 1.41],
    air: -3.0,
    series: [
      5.14, 4.96, 4.86, 4.69, 4.52, 4.35, 4.17, 3.97, 3.38, 2.4, 1.35, 1.55, 1.75, 1.91, 2.04, 2.14, 2.19, 2.23, 2.25,
      2.27, 2.27, 2.26, 2.24, 2.22, 2.19, 2.18, 2.16, 2.14, 2.12, 2.11,
    ],
  },
];
const LABELS = Array.from({ length: 30 }, (_, day) =>
  new Date(Date.UTC(2026, 10, 27 + day)).toISOString().slice(0, 10),
);
const entity = (id: string) => `sensor.screenshot_${id}`;
const all = PLACES.map(({ id }) => entity(id));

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
    view: grid({ type: CARD, places: [entity('barcelona')], show_bathing: true, grid_options: { columns: 6 } }),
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

/** The card finds waves and current through the entity registry, which a state set over the API is not in. */
async function registerSeaState(page: Page): Promise<void> {
  await page.evaluate((ids) => {
    const cards: Element[] = [];
    const walk = (root: Document | ShadowRoot) =>
      root.querySelectorAll('*').forEach((element) => {
        if (element.localName === 'sea-temperatures-card') cards.push(element);
        if (element.shadowRoot) walk(element.shadowRoot);
      });
    walk(document);
    const entities = Object.fromEntries(
      ids.flatMap((id) => [
        [id, { entity_id: id, device_id: id, platform: 'seatemperatures' }],
        ...['air', 'waves', 'current'].map((key) => [
          `${id}_${key}`,
          { entity_id: `${id}_${key}`, device_id: id, platform: 'seatemperatures', translation_key: key },
        ]),
      ]),
    );
    for (const card of cards as (Element & { hass: object })[]) {
      const { get, set } = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(card), 'hass')!;
      Object.defineProperty(card, 'hass', {
        get,
        set(hass: object) {
          set!.call(this, { ...hass, entities });
        },
      });
      card.hass = { ...card.hass };
    }
  }, all);
}

let urlPath: string;

test.beforeAll(async () => {
  for (const { id, name, country, average, air, sea, series } of PLACES) {
    await setState(entity(id), String(series.at(-1)), {
      friendly_name: name,
      unit_of_measurement: '°C',
      device_class: 'temperature',
      date: LABELS.at(-1),
      yesterday: series.at(-2),
      last_week: series.at(-8),
      average_min: average[0],
      average_avg: average[1],
      average_max: average[2],
      charts: { last_thirty: { labels: LABELS, series } },
      country,
      source: sea ? 'NOAA' : 'Alplakes',
      ice: !sea,
    });
    await setState(`${entity(id)}_air`, String(air), { unit_of_measurement: '°C', device_class: 'temperature' });
    if (!sea) continue;
    const [waves, from, current, to] = sea;
    await setState(`${entity(id)}_waves`, String(waves), { unit_of_measurement: 'm', direction: from });
    await setState(`${entity(id)}_current`, String(current), { unit_of_measurement: 'km/h', direction: to });
  }
  urlPath = await useDashboard('screenshots', { views: SHOTS.map(({ name, view }) => ({ title: name, ...view })) });
});

test.afterAll(async () => {
  for (const { id, sea } of PLACES) {
    for (const key of sea ? ['', '_air', '_waves', '_current'] : ['', '_air']) await removeState(entity(id) + key);
  }
});

for (const colorScheme of ['light', 'dark'] as const) {
  SHOTS.forEach(({ name, part, open }, index) => {
    test(`${name} ${colorScheme}`, async ({ page }) => {
      await page.emulateMedia({ colorScheme });
      // Two days after the readings, as usual: the small card dates older ones.
      await page.clock.setFixedTime(new Date('2026-12-28T12:00:00Z'));
      // High enough for the whole card: what is under the tab bar would be cut.
      await page.setViewportSize({ width: 760, height: part ? 1100 : 700 });
      await page.goto(`/${urlPath}/${index}`);
      await page.getByText('Barcelona').or(page.getByText('Miami Beach')).first().waitFor({ timeout: 60_000 });
      if (open) await page.locator(open).click();
      await registerSeaState(page);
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
