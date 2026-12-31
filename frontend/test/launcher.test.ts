import { LitElement } from 'lit';
import { afterEach, describe, expect, it, vi } from 'vitest';
import '../src/sea-temperatures-card';
import { SeaTemperaturesBadge, SeaTemperaturesTileCard } from '../src/launcher';
import { airSensors } from '../src/places';
import { HomeAssistant, LovelaceCard, SeaTemperaturesCardConfig } from '../src/types';

type Launcher = LitElement & LovelaceCard;
const TILE = 'sea-temperatures-tile-card';
const BADGE = 'sea-temperatures-badge';
const CORFU = 'sensor.seatemperatures_corfu_today';
const SYLT = 'sensor.seatemperatures_sylt_today';

function makeHass(changes: Record<string, { state?: string; attributes?: object }> = {}): HomeAssistant {
  const sensor = (id: string, state: string, yesterday: number, name: string) => ({
    entity_id: id,
    state,
    attributes: { yesterday, unit_of_measurement: '°C', friendly_name: name },
    last_changed: '',
    last_updated: '',
  });
  const states: HomeAssistant['states'] = {
    [SYLT]: sensor(SYLT, '4.4', 4.68, 'Sylt'),
    [CORFU]: sensor(CORFU, '17.0', 17.0, 'Corfu'),
    'sensor.other': sensor('sensor.other', '1', 1, 'Other'),
  };
  for (const [id, { state, attributes }] of Object.entries(changes)) {
    states[id] = {
      ...states[id],
      state: state ?? states[id].state,
      attributes: { ...states[id].attributes, ...attributes },
    };
  }
  return {
    states,
    entities: {
      [SYLT]: { entity_id: SYLT, platform: 'seatemperatures', device_id: 'sylt' },
      [CORFU]: { entity_id: CORFU, platform: 'seatemperatures', device_id: 'corfu' },
    },
    devices: { sylt: { id: 'sylt', name: 'Sylt' }, corfu: { id: 'corfu', name: 'Corfu' } },
    language: 'en',
    locale: { language: 'en', number_format: 'language', time_format: 'language' },
  } as unknown as HomeAssistant;
}

async function mount(tag: string, config: object = {}, hass = makeHass()): Promise<Launcher> {
  const el = document.createElement(tag) as Launcher;
  el.setConfig({ type: `custom:${tag}`, ...config });
  el.hass = hass;
  document.body.appendChild(el);
  await el.updateComplete;
  return el;
}

const $ = (el: LitElement, selector: string) => el.shadowRoot!.querySelector<HTMLElement>(selector);
const text = (el: LitElement, selector: string) => $(el, selector)?.textContent?.replace(/\s+/g, ' ').trim();
const texts = (el: LitElement, selector: string) =>
  [...el.shadowRoot!.querySelectorAll(selector)].map((node) => node.textContent!.replace(/\s+/g, ' ').trim());

async function open(el: Launcher) {
  $(el, 'button')!.click();
  await el.updateComplete;
  return $(el, 'dialog sea-temperatures-card') as unknown as { _config: SeaTemperaturesCardConfig; hass: unknown };
}

afterEach(() => {
  document.body.innerHTML = '';
});

describe(TILE, () => {
  it('shows reading, name, trend and rating in one row', async () => {
    const el = await mount(TILE, { places: [SYLT] });
    expect(text(el, '.reading')).toBe('4.4°');
    expect(text(el, '.name')).toBe('Sylt');
    expect(texts(el, '.fact')).toEqual(['Dangerously cold', '↓ 0.3°C']);
    expect($(el, '.row')!.getAttribute('style')).toBe('--water-color: rgb(26, 63, 184)');
    expect($(el, 'button')!.getAttribute('aria-label')).toBe('Sylt: 4.4°C, Dangerously cold, ↓ 0.3°C');
  });

  it('rates °F readings by the same limits and marks no change', async () => {
    const hass = makeHass({ [CORFU]: { state: '62.6', attributes: { unit_of_measurement: '°F' } } });
    const el = await mount(TILE, { places: [CORFU] }, hass);
    expect(text(el, '.reading')).toBe('62.6°');
    expect(texts(el, '.fact')).toEqual(['Cold', '→ 0.0°F']);
  });

  it('reads a sensor that is set to Kelvin', async () => {
    const hass = makeHass({ [CORFU]: { state: '291.15', attributes: { unit_of_measurement: 'K' } } });
    const el = await mount(TILE, { places: [CORFU] }, hass);
    expect(texts(el, '.fact')).toEqual(['Cold', '↑ 1.0K']);
  });

  it('says so for an empty row and keeps the others clickable', async () => {
    const el = await mount(TILE, { places: [null, {}, SYLT] });
    expect(texts(el, '.hint')).toEqual(['Place not found', 'Place not found']);
    expect((await open(el))._config.places).toEqual([SYLT]);
  });

  it('is as wide as its section, unless the user makes it narrower', () => {
    const card = document.createElement(TILE) as HTMLElement & { getGridOptions(): object };
    expect(card.getGridOptions()).toMatchObject({ columns: 12, min_columns: 3 });
  });

  it('has an editor that survives a place without a list', async () => {
    const editor = document.createElement(`${TILE}-editor`) as Launcher & { schema(): { name: string }[] };
    editor.setConfig({ type: `custom:${TILE}`, places: SYLT });
    expect(editor.schema()[0].name).toBe('places');
    editor.setConfig({ type: `custom:${TILE}`, places: [{ device: 'corfu' }] });
    expect(editor.schema()[0].name).toBe('card');
  });

  it('has a row per place: the picked order, or every place of this integration', async () => {
    expect(texts(await mount(TILE), '.name')).toEqual(['Corfu', 'Sylt']);
    const el = await mount(TILE, { places: [SYLT, { device: 'corfu', name: 'Holiday' }] });
    expect(texts(el, '.name')).toEqual(['Sylt', 'Holiday']);
  });

  it('compares with the average if wanted: of ten years, or else of the last 30 days', async () => {
    const card = { trend: 'average' };
    const charts = { last_thirty: { labels: ['2026-03-13', '2026-03-14'], series: [15, 16] } };
    const show = async (attributes: object, config: object = { card }) =>
      texts(await mount(TILE, { places: [CORFU], ...config }, makeHass({ [CORFU]: { attributes } })), '.fact')[1];
    expect(await show({ average_avg: 18.2, charts })).toBe('↓ 1.2°C');
    expect(await show({ charts })).toBe('↑ 1.5°C');
    expect(await show({ charts, source: 'Open-Meteo' })).toBe('↑ 1.5°C');
    // Their ten years are still loading, and could say the opposite.
    expect(await show({ charts, source: 'NOAA' })).toBeUndefined();
    expect(await show({ charts, source: 'Alplakes' })).toBeUndefined();
    expect(await show({})).toBeUndefined();
    expect(await show({ average_avg: 18.2, charts }, {})).toBe('→ 0.0°C');
  });

  it('colours a change by its direction and size', async () => {
    const color = async (yesterday: number) => {
      const el = await mount(TILE, { places: [CORFU] }, makeHass({ [CORFU]: { attributes: { yesterday } } }));
      return el.shadowRoot!.querySelectorAll('.fact')[1].querySelector('span')!.getAttribute('style');
    };
    expect(await color(16.5)).toContain('--error-color, #db4437) 70%');
    expect(await color(12)).toContain('--error-color, #db4437) 100%');
    expect(await color(17.5)).toContain('--info-color, #039be5) 70%');
    expect(await color(17)).toBeNull();
  });

  it('gives an old reading its date instead of the change', async () => {
    vi.useFakeTimers({ toFake: ['Date'], now: new Date(2026, 11, 31, 12) });
    try {
      const facts = async (date: string) => {
        const hass = makeHass({ [SYLT]: { attributes: { date } } });
        return texts(await mount(TILE, { places: [SYLT] }, hass), '.fact');
      };
      expect(await facts('2026-12-25')).toEqual(['Dangerously cold', '↓ 0.3°C']);
      expect(await facts('2026-12-24')).toEqual(['Dec 24, 2026', 'Dangerously cold']);
    } finally {
      vi.useRealTimers();
    }
  });

  it('says first that there is ice', async () => {
    const el = await mount(TILE, { places: [SYLT] }, makeHass({ [SYLT]: { state: '0.2', attributes: { ice: true } } }));
    expect(texts(el, '.fact').slice(0, 2)).toEqual(['Ice', 'Dangerously cold']);
    expect($(el, 'button')!.getAttribute('aria-label')).toContain('Ice');
    expect($(el, '.reading .ice')).not.toBeNull();
  });

  it('leaves out the waves and current of a place', async () => {
    const waves = 'sensor.seatemperatures_corfu_waves';
    const hass = makeHass();
    hass.states[waves] = {
      ...hass.states[CORFU],
      entity_id: waves,
      state: '1.2',
      attributes: { unit_of_measurement: 'm', device_class: 'distance' },
    };
    hass.entities[waves] = { entity_id: waves, platform: 'seatemperatures', device_id: 'corfu' };
    expect(texts(await mount(TILE, {}, hass), '.name')).toEqual(['Corfu', 'Sylt']);
    // Without a reading, the temperature only has its unit left.
    hass.states = { [waves]: hass.states[waves], [CORFU]: { ...hass.states[CORFU], state: 'unavailable' } };
    hass.states[CORFU].attributes = { unit_of_measurement: '°C', device_class: 'temperature' };
    const el = await mount(TILE, { places: ['corfu'] }, hass);
    expect(texts(el, '.fact')).toEqual(['No data']);

    // Picked by hand, it is no temperature either.
    const picked = await mount(TILE, { places: [waves] }, hass);
    expect($(picked, '.hint-text')!.title).toBe(`${waves} does not report a water temperature.`);

    const suggest = window.customCards!.find((card) => card.type === 'sea-temperatures-card')!.getEntitySuggestion!;
    expect(suggest(hass, waves)).toBeNull();
    expect(suggest(hass, CORFU)).not.toBeNull();
  });

  it('never takes the air for the water', async () => {
    const air = 'sensor.seatemperatures_corfu_air';
    const hass = makeHass();
    const attributes = { unit_of_measurement: '°C', device_class: 'temperature' };
    hass.entities[air] = {
      entity_id: air,
      platform: 'seatemperatures',
      device_id: 'corfu',
      translation_key: 'air',
    };
    hass.states = {
      [air]: { ...hass.states[CORFU], entity_id: air, state: '30.5', attributes },
      [CORFU]: { ...hass.states[CORFU], state: 'unavailable', attributes },
    };
    // Every place, and the device of one: the water has no reading, so neither has the row.
    for (const config of [{}, { places: ['corfu'] }]) {
      const el = await mount(TILE, config, hass);
      expect(texts(el, '.fact')).toEqual(['No data']);
    }
    const picked = await mount(TILE, { places: [air] }, hass);
    expect($(picked, '.hint-text')!.title).toBe(`${air} does not report a water temperature.`);
    const suggest = window.customCards!.find((card) => card.type === 'sea-temperatures-card')!.getEntitySuggestion!;
    expect(suggest(hass, air)).toBeNull();
    expect(airSensors(hass)).toEqual([air]);
  });

  it('leaves area and country to the tooltip, but keeps a name the user gave', async () => {
    const hass = makeHass({ [CORFU]: { attributes: { place: 'Corfu' } } });
    hass.devices.corfu = { id: 'corfu', name: 'Corfu (Ionian Islands, Greece)' };
    const el = await mount(TILE, { places: [CORFU] }, hass);
    expect(text(el, '.name')).toBe('Corfu');
    expect($(el, 'button')!.title).toContain('Corfu (Ionian Islands, Greece): ');

    hass.devices.corfu = { ...hass.devices.corfu, name_by_user: 'Our beach' };
    expect(text(await mount(TILE, { places: [CORFU] }, hass), '.name')).toBe('Our beach');
  });

  it('says so without a reading, a known place or any place', async () => {
    const silent = await mount(TILE, { places: [SYLT] }, makeHass({ [SYLT]: { state: 'unavailable' } }));
    expect(texts(silent, '.fact')).toEqual(['No data']);
    expect($(silent, '.reading ha-icon')).not.toBeNull();
    expect($(silent, '.row')!.getAttribute('style')).toBeNull();
    const gone = await mount(TILE, { places: ['sensor.gone'] });
    expect(text(gone, '.hint')).toBe('Place not found');
    expect($(gone, '.hint-text')!.title).toBe('Entity sensor.gone was not found.');
    expect(text(await mount(TILE, {}, { ...makeHass(), entities: {} }), '.hint')).toBe('No places set up yet.');
  });

  it('follows its own sensors only', async () => {
    const el = await mount(TILE, { places: [SYLT] });
    const render = vi.spyOn(el as unknown as { render: () => unknown }, 'render');
    const { entities, devices, locale } = el.hass!;
    const next = (changes: Parameters<typeof makeHass>[0]) => ({ ...makeHass(changes), entities, devices, locale });
    // Only the changed sensor is a new object, as in Home Assistant.
    el.hass = { ...el.hass!, states: { ...el.hass!.states, 'sensor.other': next({}).states['sensor.other'] } };
    await el.updateComplete;
    expect(render).not.toHaveBeenCalled();
    el.hass = { ...el.hass!, states: { ...el.hass!.states, [SYLT]: next({ [SYLT]: { state: '16' } }).states[SYLT] } };
    await el.updateComplete;
    expect(text(el, '.reading')).toBe('16.0°');
  });
});

describe(BADGE, () => {
  it('shows a reading that matches its rating, with the name', async () => {
    // Rounded to 21° it would be refreshing.
    const el = await mount(BADGE, { place: SYLT }, makeHass({ [SYLT]: { state: '20.6' } }));
    expect(text(el, '.reading')).toBe('20.6°');
    expect(texts(el, '.fact')[0]).toBe('Cold');
    expect(text(el, '.name')).toBe('Sylt');
  });

  it('asks for a place without one, and says when it is gone', async () => {
    expect(text(await mount(BADGE), '.badge')).toBe('Select a place');
    expect(text(await mount(BADGE, { place: 'sensor.gone' }), '.badge')).toBe('Place not found');
  });

  it('takes an own name, and can hide it from view only', async () => {
    const el = await mount(BADGE, { place: SYLT, name: 'Island', show_name: false });
    expect($(el, '.name')).toBeNull();
    expect($(el, 'button')!.title).toContain('Island: ');
    expect((await open(el))._config.places).toEqual([{ device: SYLT, name: 'Island' }]);
  });

  it('suggests a place of this integration', () => {
    expect(SeaTemperaturesBadge.getStubConfig(makeHass())).toEqual({ place: CORFU });
    expect(SeaTemperaturesBadge.getStubConfig()).toEqual({});
    expect(SeaTemperaturesTileCard.getStubConfig()).toEqual({});
  });
});

describe('the dialog', () => {
  it('shows the tapped place in the full card, with the given options and new readings', async () => {
    const el = await mount(TILE, { places: [CORFU, SYLT], card: { show_bathing: true } });
    const card = await open(el);
    expect(card._config).toMatchObject({ places: [CORFU], show_bathing: true });
    expect($(el, 'dialog')!.getAttribute('aria-label')).toBe('Corfu');
    const hass = makeHass();
    el.hass = hass;
    await el.updateComplete;
    expect(card.hass).toBe(hass);
  });

  it.each([
    ['the X', (el: Launcher) => $(el, '.close')!.click()],
    ['a tap beside the card', (el: Launcher) => $(el, 'dialog')!.click()],
    ['more-info', (el: Launcher) => $(el, 'dialog')!.dispatchEvent(new CustomEvent('hass-more-info'))],
    ['Escape', (el: Launcher) => $(el, 'dialog')!.dispatchEvent(new Event('close'))],
    ['leaving the view', (el: Launcher) => el.remove()],
  ])('closes with %s', async (_, close) => {
    const el = await mount(BADGE, { place: SYLT });
    await open(el);
    close(el);
    await el.updateComplete;
    expect($(el, 'dialog')).toBeNull();
  });

  it('stays open when a press on the card is released beside it, but not for the next tap', async () => {
    const el = await mount(BADGE, { place: SYLT });
    const card = (await open(el)) as unknown as HTMLElement;
    const dialog = $(el, 'dialog')!;
    const press = (target: HTMLElement) =>
      target.dispatchEvent(new Event('pointerdown', { bubbles: true, composed: true }));
    press(card);
    dialog.click();
    await el.updateComplete;
    expect($(el, 'dialog')).not.toBeNull();
    // By keyboard, the X gets no press of its own.
    $(el, '.close')!.click();
    await el.updateComplete;
    expect($(el, 'dialog')).toBeNull();

    await open(el);
    press($(el, 'dialog')!);
    $(el, 'dialog')!.click();
    await el.updateComplete;
    expect($(el, 'dialog')).toBeNull();
  });

  it('stays open for a tap on the card', async () => {
    const el = await mount(BADGE, { place: SYLT });
    ((await open(el)) as unknown as HTMLElement).click();
    await el.updateComplete;
    expect($(el, 'dialog')).not.toBeNull();
  });
});

describe('the editors', () => {
  type Editor = LitElement & {
    setConfig(config: object): void;
    hass?: HomeAssistant;
    schema(): { name: string; selector?: object }[];
  };
  const edit = async (tag: string, config: object) => {
    const el = document.createElement(`${tag}-editor`) as Editor;
    el.setConfig({ type: `custom:${tag}`, ...config });
    el.hass = makeHass();
    document.body.appendChild(el);
    await el.updateComplete;
    return el;
  };

  it('saves only what differs from the defaults', async () => {
    const el = await edit(BADGE, { place: SYLT });
    const changed = vi.fn();
    el.addEventListener('config-changed', (ev) => changed((ev as CustomEvent).detail.config));
    const send = (value: object) =>
      $(el, 'ha-form')!.dispatchEvent(new CustomEvent('value-changed', { detail: { value } }));
    send({ show_name: true, name: '', card: { show_chart: true, show_bathing: false } });
    expect(changed).toHaveBeenLastCalledWith({ type: `custom:${BADGE}`, place: SYLT });
    send({ show_name: false, card: { show_bathing: true } });
    expect(changed).toHaveBeenLastCalledWith({
      type: `custom:${BADGE}`,
      place: SYLT,
      show_name: false,
      card: { show_bathing: true },
    });
  });

  it('leaves the air out of the pickers', async () => {
    const air = 'sensor.seatemperatures_corfu_air';
    const hass = makeHass();
    hass.entities[air] = { entity_id: air, platform: 'seatemperatures', translation_key: 'air' };
    for (const [tag, config, name] of [
      [TILE, {}, 'places'],
      [BADGE, { place: SYLT }, 'place'],
    ] as const) {
      const el = await edit(tag, config);
      el.hass = hass;
      const { selector } = el.schema().find((field) => field.name === name)!;
      expect(selector).toMatchObject({ entity: { exclude_entities: [air] } });
    }
  });

  it('leaves places alone that the picker cannot show', async () => {
    const names = async (places?: unknown[]) => (await edit(TILE, { places })).schema().map(({ name }) => name);
    expect(await names()).toEqual(['places', 'card']);
    expect(await names([SYLT])).toEqual(['places', 'card']);
    expect(await names([SYLT, { device: 'corfu', name: 'Holiday' }])).toEqual(['card']);
  });
});
