import { describe, it, expect } from 'vitest';
import { SeaTemperaturesCard } from '../src/sea-temperatures-card';
import { HomeAssistant, SeaTemperaturesCardConfig } from '../src/types';

interface CardTestHarness {
  hass: HomeAssistant;
  _fetchChartData: () => void;
  _chartData: Record<string, { date: Date; value: number }[]>;
  _historyState: Record<string, string>;
}

describe('SeaTemperaturesCard', () => {
  describe('Initialization and Configuration', () => {
    it('is defined', () => {
      expect(customElements.get('sea-temperatures-card')).toBeDefined();
    });

    it('sets config correctly', () => {
      const card = new SeaTemperaturesCard();
      const config = {
        type: 'custom:sea-temperatures-card',
        places: [{ device: 'test-device', name: 'Test Place' }],
      };
      card.setConfig(config as unknown as SeaTemperaturesCardConfig);
      expect(
        ((card as unknown as { _config: SeaTemperaturesCardConfig })._config.places[0] as { name: string }).name,
      ).toBe('Test Place');
    });

    it('throws error if places are missing', () => {
      const card = new SeaTemperaturesCard();
      expect(() =>
        card.setConfig({ type: 'custom:sea-temperatures-card' } as unknown as SeaTemperaturesCardConfig),
      ).toThrow('You need to define at least one place.');
    });

    it('prioritizes entities with historical attributes', () => {
      const card = new SeaTemperaturesCard();
      const config: SeaTemperaturesCardConfig = {
        type: 'custom:sea-temperatures-card',
        places: [{ device: 'device-1' }],
      };
      const hass = {
        states: {
          'sensor.temp_sensor': {
            entity_id: 'sensor.temp_sensor',
            state: '20.0',
            attributes: { unit_of_measurement: '°C' },
          },
          'sensor.sea_temp_sensor': {
            entity_id: 'sensor.sea_temp_sensor',
            state: '21.0',
            attributes: { unit_of_measurement: '°C', yesterday: '20.5' },
          },
        },
        entities: {
          'sensor.temp_sensor': { device_id: 'device-1' },
          'sensor.sea_temp_sensor': { device_id: 'device-1' },
        },
        devices: {
          'device-1': { id: 'device-1', name: 'Test Device' },
        },
        localize: (key: string) => key,
      } as unknown as HomeAssistant;

      card.setConfig(config);
      const data = (
        card as unknown as { _getPlacesData: (h: HomeAssistant, c: SeaTemperaturesCardConfig) => unknown[] }
      )._getPlacesData(hass, config) as Record<string, unknown>[];
      expect(data[0].entity_id).toBe('sensor.sea_temp_sensor');
      expect(data[0].yesterday).toBe('20.5');
    });
  });

  describe('Chart Data Parsing', () => {
    it('parses chart data from charts attribute correctly', () => {
      const card = new SeaTemperaturesCard();
      const config: SeaTemperaturesCardConfig = {
        type: 'custom:sea-temperatures-card',
        places: [{ device: 'device-1' }],
      };
      const hass = {
        states: {
          'sensor.sea_temp_sensor': {
            entity_id: 'sensor.sea_temp_sensor',
            state: '21.0',
            attributes: {
              unit_of_measurement: '°C',
              charts: {
                last_thirty: {
                  labels: ['2026-03-12', '2026-03-13'],
                  series: [20.5, 21.0],
                },
              },
            },
          },
        },
        entities: {
          'sensor.sea_temp_sensor': { device_id: 'device-1' },
        },
        devices: {
          'device-1': { id: 'device-1', name: 'Test Device' },
        },
      } as unknown as HomeAssistant;

      card.setConfig(config);
      (card as unknown as CardTestHarness).hass = hass;

      (card as unknown as CardTestHarness)._fetchChartData();

      const chartData = (card as unknown as CardTestHarness)._chartData['sensor.sea_temp_sensor'];
      expect(chartData).toBeDefined();
      expect(chartData.length).toBe(2);
      expect(chartData[0].value).toBe(20.5);
      expect(chartData[1].value).toBe(21.0);
      expect(chartData[0].date).toBeInstanceOf(Date);
    });

    it('handles missing charts attribute without error', () => {
      const card = new SeaTemperaturesCard();
      const config: SeaTemperaturesCardConfig = {
        type: 'custom:sea-temperatures-card',
        places: [{ device: 'device-1' }],
      };
      const hass = {
        states: {
          'sensor.sea_temp_sensor': {
            entity_id: 'sensor.sea_temp_sensor',
            state: '21.0',
            attributes: {},
          },
        },
        entities: {
          'sensor.sea_temp_sensor': { device_id: 'device-1' },
        },
        devices: {
          'device-1': { id: 'device-1', name: 'Test Device' },
        },
      } as unknown as HomeAssistant;

      card.setConfig(config);
      (card as unknown as CardTestHarness).hass = hass;

      (card as unknown as CardTestHarness)._fetchChartData();

      const chartData = (card as unknown as CardTestHarness)._chartData;
      expect(chartData).toEqual({});
    });

    it('ignores invalid charts data length mismatch', () => {
      const card = new SeaTemperaturesCard();
      const config: SeaTemperaturesCardConfig = {
        type: 'custom:sea-temperatures-card',
        places: [{ device: 'device-1' }],
      };
      const hass = {
        states: {
          'sensor.sea_temp_sensor': {
            entity_id: 'sensor.sea_temp_sensor',
            state: '21.0',
            attributes: {
              charts: {
                last_thirty: {
                  labels: ['2026-03-12'],
                  series: [20.5, 21.0], // mismatch
                },
              },
            },
          },
        },
        entities: {
          'sensor.sea_temp_sensor': { device_id: 'device-1' },
        },
        devices: {
          'device-1': { id: 'device-1', name: 'Test Device' },
        },
      } as unknown as HomeAssistant;

      card.setConfig(config);
      (card as unknown as CardTestHarness).hass = hass;

      (card as unknown as CardTestHarness)._fetchChartData();

      const chartData = (card as unknown as CardTestHarness)._chartData;
      expect(chartData['sensor.sea_temp_sensor']).toBeUndefined();
    });
  });

  describe('Editor Configuration Rendering', () => {
    // Helper to setup card and render its shadow DOM
    const setupCard = async (configOptions: Partial<SeaTemperaturesCardConfig>) => {
      const card = new SeaTemperaturesCard();

      const config: SeaTemperaturesCardConfig = {
        type: 'custom:sea-temperatures-card',
        places: [{ device: 'device-1' }],
        ...configOptions,
      };

      const hass = {
        states: {
          'sensor.sea_temp_sensor': {
            entity_id: 'sensor.sea_temp_sensor',
            state: '21.0',
            last_updated: '2026-03-15T12:00:00.000Z',
            attributes: {
              unit_of_measurement: '°C',
              yesterday: '20.5',
              last_week: '19.0',
              average_avg: '18.0',
              charts: {
                last_thirty: {
                  labels: ['2026-03-12', '2026-03-13'],
                  series: [20.5, 21.0],
                },
              },
            },
          },
        },
        entities: {
          'sensor.sea_temp_sensor': { device_id: 'device-1' },
        },
        devices: {
          'device-1': { id: 'device-1', name: 'Test Device' },
        },
        localize: (key: string) => key,
      } as unknown as HomeAssistant;

      card.setConfig(config);
      card.hass = hass;

      // Mount the element to DOM to trigger Lit's render cycle
      document.body.appendChild(card);
      await card.updateComplete;

      return card;
    };

    it('renders the title if set', async () => {
      const card = await setupCard({ title: 'My Custom Ocean' });
      const header = card.shadowRoot?.querySelector('ha-card') as HTMLElement & { header?: string };
      expect(header?.header).toBe('My Custom Ocean');
      card.remove();
    });

    it('renders stats blocks strictly when show_stats is true or omitted', async () => {
      const cardEnabled = await setupCard({ show_stats: true });
      expect(cardEnabled.shadowRoot?.querySelector('.stats-grid')).not.toBeNull();
      cardEnabled.remove();

      const cardDisabled = await setupCard({ show_stats: false });
      expect(cardDisabled.shadowRoot?.querySelector('.stats-grid')).toBeNull();
      cardDisabled.remove();
    });

    it('renders the bathing scale only when show_bathing is set', async () => {
      const cardDefault = await setupCard({});
      expect(cardDefault.shadowRoot?.querySelector('.bathing')).toBeNull();
      cardDefault.remove();

      const cardEnabled = await setupCard({ show_bathing: true });
      expect(cardEnabled.shadowRoot?.querySelector('.bathing')).not.toBeNull();
      cardEnabled.remove();
    });

    it.each([
      ['-1.8', '°C', 'Dangerously cold', '0.0%'],
      ['14.9', '°C', 'Dangerously cold', '46.6%'],
      ['15', '°C', 'Cold', '46.9%'],
      ['21', '°C', 'Refreshing', '65.6%'],
      ['25', '°C', 'Warm', '78.1%'],
      ['40', '°C', 'Warm', '100.0%'],
      ['68', '°F', 'Cold', '62.5%'],
      ['69.8', '°F', 'Refreshing', '65.6%'],
      ['294.15', 'K', 'Refreshing', '65.6%'],
    ])('rates %s%s as %s', async (state, unit, level, left) => {
      const card = await setupCard({ show_bathing: true });
      const sensor = card.hass.states['sensor.sea_temp_sensor'];
      card.hass = {
        ...card.hass,
        states: {
          'sensor.sea_temp_sensor': {
            ...sensor,
            state,
            attributes: { ...sensor.attributes, unit_of_measurement: unit },
          },
        },
      } as HomeAssistant;
      await card.updateComplete;

      const root = card.shadowRoot!;
      expect(root.querySelector('.bathing-level')?.textContent).toBe(level);
      expect(root.querySelector('.bathing-marker')?.getAttribute('style')).toBe(`left: ${left}`);
      const limits = [...root.querySelectorAll('.bathing-limit')].map((limit) => limit.textContent);
      expect(limits).toEqual(
        { '°F': ['77°', '70°', '59°'], K: ['298°', '294°', '288°'] }[unit] ?? ['25°', '21°', '15°'],
      );
      card.remove();
    });

    it('shows the other places when one state only looks like a number', async () => {
      const card = await setupCard({ show_bathing: true });
      const sensor = card.hass.states['sensor.sea_temp_sensor'];
      card.hass = { ...card.hass, states: { 'sensor.sea_temp_sensor': { ...sensor, state: '21,5' } } } as HomeAssistant;
      await card.updateComplete;
      expect(card.shadowRoot?.querySelector('.entity-warning')).not.toBeNull();
      expect(card.shadowRoot?.textContent).not.toContain('NaN');
      card.remove();
    });

    it.each([
      ['Corfu (Ionian Islands, Greece)', null],
      ['Corfu', 'Greece'],
    ])('names the country of %s once', async (name, country) => {
      const card = await setupCard({ show_country: true });
      const sensor = card.hass.states['sensor.sea_temp_sensor'];
      card.hass = {
        ...card.hass,
        devices: { 'device-1': { id: 'device-1', name } },
        states: { 'sensor.sea_temp_sensor': { ...sensor, attributes: { ...sensor.attributes, country: 'Greece' } } },
      } as HomeAssistant;
      await card.updateComplete;
      expect(card.shadowRoot?.querySelector('.place-country')?.textContent ?? null).toBe(country);
      card.remove();
    });

    it('leaves the bathing scale out while the place is unavailable', async () => {
      const card = await setupCard({ show_bathing: true });
      const sensor = card.hass.states['sensor.sea_temp_sensor'];
      card.hass = {
        ...card.hass,
        states: { 'sensor.sea_temp_sensor': { ...sensor, state: 'unavailable' } },
      } as HomeAssistant;
      await card.updateComplete;
      expect(card.shadowRoot?.querySelector('.bathing')).toBeNull();
      card.remove();
    });

    it('renders SVG chart container strictly when show_chart is true or omitted', async () => {
      const cardEnabled = await setupCard({ show_chart: true });
      expect(cardEnabled.shadowRoot?.querySelector('.chart-container')).not.toBeNull();
      cardEnabled.remove();

      const cardDisabled = await setupCard({ show_chart: false });
      expect(cardDisabled.shadowRoot?.querySelector('.chart-container')).toBeNull();
      cardDisabled.remove();
    });

    it('renders last_updated strictly when show_last_updated is true or omitted', async () => {
      const cardEnabled = await setupCard({ show_last_updated: true });
      expect(cardEnabled.shadowRoot?.querySelector('.last-updated')).not.toBeNull();
      cardEnabled.remove();

      const cardDisabled = await setupCard({ show_last_updated: false });
      expect(cardDisabled.shadowRoot?.querySelector('.last-updated')).toBeNull();
      cardDisabled.remove();
    });

    it('shows the measurement date instead of the state write time', async () => {
      const card = await setupCard({});
      const base = card.hass.states['sensor.sea_temp_sensor'];
      card.hass = {
        ...card.hass,
        language: 'en',
        states: {
          'sensor.sea_temp_sensor': {
            ...base,
            last_updated: '2026-11-13T08:00:00.000Z',
            attributes: { ...base.attributes, date: '2026-03-14' },
          },
        },
      } as unknown as HomeAssistant;
      await card.updateComplete;
      expect(card.shadowRoot?.querySelector('.last-updated')?.textContent?.trim()).toBe('Mar 14, 2026');
      card.remove();
    });

    it('falls back to last_updated when the entity has no date attribute', async () => {
      const card = await setupCard({});
      const text = card.shadowRoot?.querySelector('.last-updated')?.textContent?.trim();
      expect(text).toContain('Mar');
      expect(text).toMatch(/\d{2}:\d{2}|AM|PM/);
      card.remove();
    });

    it("rounds the reading to the entity's display_precision", async () => {
      const card = await setupCard({});
      const hass = {
        ...card.hass,
        states: {
          'sensor.sea_temp_sensor': { ...card.hass.states['sensor.sea_temp_sensor'], state: '9.09' },
        },
        entities: { 'sensor.sea_temp_sensor': { device_id: 'device-1', display_precision: 1 } },
        locale: { language: 'en', number_format: 'language' },
      } as unknown as HomeAssistant;
      card.hass = hass;
      await card.updateComplete;
      expect(card.shadowRoot?.querySelector('.temp-value')?.textContent?.trim()).toBe('9.1');
      card.remove();
    });

    it.each([
      [
        'display precision',
        { entities: { 'sensor.sea_temp_sensor': { device_id: 'device-1', display_precision: 2 } } },
        '.temp-value',
        '21.00',
      ],
      [
        'number format',
        { locale: { language: 'en', number_format: 'decimal_comma' } },
        '.stat-item:first-child .stat-value',
        '20,5°C',
      ],
      ['device name', { devices: { 'device-1': { id: 'device-1', name: 'Renamed' } } }, '.place-name', 'Renamed'],
    ])('applies a changed %s without waiting for a new reading', async (_name, change, selector, expected) => {
      const card = await setupCard({});
      expect(card.shadowRoot?.querySelector(selector)?.textContent?.trim()).not.toBe(expected);

      card.hass = { ...card.hass, ...change } as unknown as HomeAssistant;
      await card.updateComplete;

      expect(card.shadowRoot?.querySelector(selector)?.textContent?.trim()).toBe(expected);
      card.remove();
    });

    it('renders trend icons strictly when show_trend is true or omitted', async () => {
      // For this to show we need history fetched (which sets _historyState)
      const cardEnabled = await setupCard({ show_trend: true });

      expect(cardEnabled.shadowRoot?.querySelector('.current-trend')).not.toBeNull();
      expect(cardEnabled.shadowRoot?.querySelector('.current-trend.pos')).not.toBeNull();
      cardEnabled.remove();

      const cardDisabled = await setupCard({ show_trend: false });
      expect(cardDisabled.shadowRoot?.querySelector('.current-trend')).toBeNull();
      cardDisabled.remove();
    });

    it('sets the correct default smoothing type', async () => {
      // should default to smooth
      const card = await setupCard({ show_chart: true });
      expect((card as unknown as { _config: SeaTemperaturesCardConfig })._config.chart_smoothing).toBe('smooth');
      card.remove();
    });

    it('honors explicitly defined chart smoothing properties', async () => {
      const cardStep = await setupCard({ show_chart: true, chart_smoothing: 'step' });
      expect((cardStep as unknown as { _config: SeaTemperaturesCardConfig })._config.chart_smoothing).toBe('step');
      cardStep.remove();

      const cardLinear = await setupCard({ show_chart: true, chart_smoothing: 'linear' });
      expect((cardLinear as unknown as { _config: SeaTemperaturesCardConfig })._config.chart_smoothing).toBe('linear');
      cardLinear.remove();
    });

    it('renders country name when show_country is true', async () => {
      const card = await setupCard({ show_country: true });
      // Add country to state attributes for testing - properly clone to trigger update
      const oldState = card.hass.states['sensor.sea_temp_sensor'];
      const hass = {
        ...card.hass,
        states: {
          ...card.hass.states,
          'sensor.sea_temp_sensor': {
            ...oldState,
            attributes: {
              ...oldState.attributes,
              country: 'Germany',
            },
          },
        },
      };
      card.hass = hass as unknown as HomeAssistant;
      await card.updateComplete;

      const country = card.shadowRoot?.querySelector('.place-country');
      expect(country).not.toBeNull();
      expect(country?.textContent).toBe('Germany');
      card.remove();
    });

    it('does not render country name when show_country is false', async () => {
      const card = await setupCard({ show_country: false });
      const oldState = card.hass.states['sensor.sea_temp_sensor'];
      const hass = {
        ...card.hass,
        states: {
          ...card.hass.states,
          'sensor.sea_temp_sensor': {
            ...oldState,
            attributes: {
              ...oldState.attributes,
              country: 'Germany',
            },
          },
        },
      };
      card.hass = hass as unknown as HomeAssistant;
      await card.updateComplete;

      const country = card.shadowRoot?.querySelector('.place-country');
      expect(country).toBeNull();
      card.remove();
    });
  });

  describe('Data Sorting', () => {
    const setupSortingTest = async (sortBy: string) => {
      const card = new SeaTemperaturesCard();
      const config: SeaTemperaturesCardConfig = {
        type: 'custom:sea-temperatures-card',
        places: [{ device: 'device-1' }, { device: 'device-2' }, { device: 'device-3' }],
        sort_by: sortBy as SeaTemperaturesCardConfig['sort_by'],
      };

      const hass = {
        states: {
          'sensor.a_temp': {
            entity_id: 'sensor.a_temp',
            state: '25.0',
            attributes: { friendly_name: 'Zebra Beach' },
          },
          'sensor.b_temp': {
            entity_id: 'sensor.b_temp',
            state: '15.0',
            attributes: { friendly_name: 'Apple Beach' },
          },
          'sensor.c_temp': {
            entity_id: 'sensor.c_temp',
            state: '20.0',
            attributes: { friendly_name: 'Middle Beach' },
          },
        },
        entities: {
          'sensor.a_temp': { device_id: 'device-1' },
          'sensor.b_temp': { device_id: 'device-2' },
          'sensor.c_temp': { device_id: 'device-3' },
        },
        devices: {
          'device-1': { id: 'device-1', name: 'Zebra Beach' },
          'device-2': { id: 'device-2', name: 'Apple Beach' },
          'device-3': { id: 'device-3', name: 'Middle Beach' },
        },
        localize: (key: string) => key,
      } as unknown as HomeAssistant;

      card.setConfig(config);
      const data = (
        card as unknown as {
          _getPlacesData: (h: HomeAssistant, c: SeaTemperaturesCardConfig) => { name: string; temperature: string }[];
        }
      )._getPlacesData(hass, config);
      return data;
    };

    it('sorts places by name', async () => {
      const data = await setupSortingTest('name');
      expect(data[0].name).toBe('Apple Beach');
      expect(data[1].name).toBe('Middle Beach');
      expect(data[2].name).toBe('Zebra Beach');
    });

    it('sorts places by temperature ascending', async () => {
      const data = await setupSortingTest('temp_asc');
      expect(data[0].temperature).toBe('15.0');
      expect(data[1].temperature).toBe('20.0');
      expect(data[2].temperature).toBe('25.0');
    });

    it('sorts places by temperature descending', async () => {
      const data = await setupSortingTest('temp_desc');
      expect(data[0].temperature).toBe('25.0');
      expect(data[1].temperature).toBe('20.0');
      expect(data[2].temperature).toBe('15.0');
    });
  });

  describe('Chart Label Parsing', () => {
    const parse = (label: string, now: Date) =>
      (
        new SeaTemperaturesCard() as unknown as {
          _parseChartLabel: (l: string, n: Date) => Date | undefined;
        }
      )._parseChartLabel(label, now);

    it('parses ISO labels with an explicit year', () => {
      const date = parse('2025-12-28', new Date(2026, 0, 5));
      expect(date?.getFullYear()).toBe(2025);
      expect(date?.getMonth()).toBe(11);
      expect(date?.getDate()).toBe(28);
    });

    it('rolls legacy MM-DD labels back across the new year', () => {
      // On 5 Jan 2026, a "12-28" label is December 2025, not December 2026.
      const date = parse('12-28', new Date(2026, 0, 5));
      expect(date?.getFullYear()).toBe(2025);
      expect(date?.getMonth()).toBe(11);
    });

    it('keeps legacy MM-DD labels in the current year when not in the future', () => {
      const date = parse('03-12', new Date(2026, 4, 1));
      expect(date?.getFullYear()).toBe(2026);
      expect(date?.getMonth()).toBe(2);
    });

    it('rejects unparseable labels', () => {
      expect(parse('not-a-date', new Date(2026, 4, 1))).toBeUndefined();
      expect(parse('2026', new Date(2026, 4, 1))).toBeUndefined();
    });
  });

  describe('Chart Refresh', () => {
    const stateWithLabels = (labels: string[], series: number[]) => ({
      entity_id: 'sensor.sea_temp_sensor',
      state: '21.0',
      last_updated: '2026-03-15T12:00:00.000Z',
      attributes: {
        unit_of_measurement: '°C',
        charts: { last_thirty: { labels, series } },
      },
    });

    const hassWith = (state: unknown) =>
      ({
        states: { 'sensor.sea_temp_sensor': state },
        entities: { 'sensor.sea_temp_sensor': { device_id: 'device-1' } },
        devices: { 'device-1': { id: 'device-1', name: 'Test Device' } },
        localize: (key: string) => key,
      }) as unknown as HomeAssistant;

    it('shows 30-day values while there is no 10-year average', async () => {
      const show = async (attributes: Record<string, unknown>) => {
        const state = stateWithLabels(['2026-03-11', '2026-03-12', '2026-03-13', '2026-03-14'], [20, 20, 20, 24]);
        const card = new SeaTemperaturesCard();
        card.setConfig({ type: 'custom:sea-temperatures-card', places: [{ device: 'device-1' }] });
        card.hass = hassWith({ ...state, attributes: { ...state.attributes, ...attributes } });
        document.body.appendChild(card);
        await card.updateComplete;
        const texts = (selector: string) =>
          [...card.shadowRoot!.querySelectorAll(selector)].map((el) => el.textContent?.trim());
        const result = { stats: texts('.stat-item span'), lines: texts('.ref-label') };
        card.remove();
        return result;
      };

      expect(await show({})).toEqual({
        stats: ['30-Day Avg', '21°C'],
        lines: ['Min 20.0°C', 'Max 24.0°C', 'Avg 21.0°C'],
      });
      expect(await show({ average_min: 17, average_max: 25, average_avg: 22 })).toEqual({
        stats: ['10-Year Avg', '22°C'],
        lines: ['Min 17.0°C', 'Max 25.0°C', 'Avg 22.0°C'],
      });
    });

    it('recomputes the series when the charts attribute changes', async () => {
      const card = new SeaTemperaturesCard();
      card.setConfig({
        type: 'custom:sea-temperatures-card',
        places: [{ device: 'device-1' }],
      } as unknown as SeaTemperaturesCardConfig);

      card.hass = hassWith(stateWithLabels(['2026-03-12', '2026-03-13'], [20.5, 21.0]));
      document.body.appendChild(card);
      await card.updateComplete;

      const harness = card as unknown as CardTestHarness;
      expect(harness._chartData['sensor.sea_temp_sensor'].length).toBe(2);

      // A coordinator refresh replaces the state (and the charts object).
      card.hass = hassWith(stateWithLabels(['2026-03-12', '2026-03-13', '2026-03-14'], [20.5, 21.0, 21.5]));
      await card.updateComplete;

      const points = harness._chartData['sensor.sea_temp_sensor'];
      expect(points.length).toBe(3);
      expect(points[2].value).toBe(21.5);

      card.remove();
    });

    it('builds the series for a place added after first render', async () => {
      const card = new SeaTemperaturesCard();
      card.setConfig({
        type: 'custom:sea-temperatures-card',
        places: [{ device: 'device-1' }],
      } as unknown as SeaTemperaturesCardConfig);

      const second = {
        entity_id: 'sensor.second_sensor',
        state: '18.0',
        last_updated: '2026-03-15T12:00:00.000Z',
        attributes: {
          unit_of_measurement: '°C',
          charts: { last_thirty: { labels: ['2026-03-12', '2026-03-13'], series: [17.5, 18.0] } },
        },
      };

      card.hass = {
        states: {
          'sensor.sea_temp_sensor': stateWithLabels(['2026-03-12', '2026-03-13'], [20.5, 21.0]),
          'sensor.second_sensor': second,
        },
        entities: {
          'sensor.sea_temp_sensor': { device_id: 'device-1' },
          'sensor.second_sensor': { device_id: 'device-2' },
        },
        devices: {
          'device-1': { id: 'device-1', name: 'Test Device' },
          'device-2': { id: 'device-2', name: 'Second Device' },
        },
        localize: (key: string) => key,
      } as unknown as HomeAssistant;

      document.body.appendChild(card);
      await card.updateComplete;

      const harness = card as unknown as CardTestHarness;
      expect(harness._chartData['sensor.sea_temp_sensor']?.length).toBe(2);
      expect(harness._chartData['sensor.second_sensor']).toBeUndefined();

      // Adding a place must not require a page reload to get its chart.
      (card as unknown as { _config: SeaTemperaturesCardConfig })._config = {
        type: 'custom:sea-temperatures-card',
        places: [{ device: 'device-1' }, { device: 'device-2' }],
      } as unknown as SeaTemperaturesCardConfig;
      card.requestUpdate('_config');
      await card.updateComplete;

      expect(harness._chartData['sensor.second_sensor']?.length).toBe(2);
      card.remove();
    });
  });

  describe('Unavailable Places', () => {
    const setupUnavailable = async (state: string) => {
      const card = new SeaTemperaturesCard();
      card.setConfig({
        type: 'custom:sea-temperatures-card',
        places: [{ device: 'device-1' }],
      } as unknown as SeaTemperaturesCardConfig);

      card.hass = {
        states: {
          'sensor.sea_temp_sensor': {
            entity_id: 'sensor.sea_temp_sensor',
            state,
            last_updated: '2026-03-15T12:00:00.000Z',
            attributes: { unit_of_measurement: '°C', yesterday: '20.5' },
          },
        },
        entities: { 'sensor.sea_temp_sensor': { device_id: 'device-1' } },
        devices: { 'device-1': { id: 'device-1', name: 'Test Device' } },
        localize: (key: string) => key,
      } as unknown as HomeAssistant;

      document.body.appendChild(card);
      await card.updateComplete;
      return card;
    };

    it('renders a placeholder instead of the raw state text', async () => {
      const card = await setupUnavailable('unavailable');
      const value = card.shadowRoot?.querySelector('.temp-value');
      expect(value?.classList.contains('unavailable')).toBe(true);
      expect(value?.textContent?.trim()).not.toContain('unavailable');
      // The state's own time is that of the last restart, not of a reading.
      expect(card.shadowRoot?.querySelector('.last-updated')?.textContent).toBe('No data');
      // No misleading trend delta against a missing reading.
      expect(card.shadowRoot?.querySelector('.current-trend')).toBeNull();
      card.remove();
    });

    it('treats unknown the same way', async () => {
      const card = await setupUnavailable('unknown');
      expect(card.shadowRoot?.querySelector('.temp-value.unavailable')).not.toBeNull();
      card.remove();
    });

    it('sorts unavailable places last regardless of direction', async () => {
      const card = new SeaTemperaturesCard();
      const config = {
        type: 'custom:sea-temperatures-card',
        places: [{ device: 'device-1' }, { device: 'device-2' }],
        sort_by: 'temp_asc',
      } as unknown as SeaTemperaturesCardConfig;

      const hass = {
        states: {
          'sensor.dead': { entity_id: 'sensor.dead', state: 'unavailable', attributes: {} },
          'sensor.alive': { entity_id: 'sensor.alive', state: '15.0', attributes: {} },
        },
        entities: {
          'sensor.dead': { device_id: 'device-1' },
          'sensor.alive': { device_id: 'device-2' },
        },
        devices: {
          'device-1': { id: 'device-1', name: 'Dead' },
          'device-2': { id: 'device-2', name: 'Alive' },
        },
        localize: (key: string) => key,
      } as unknown as HomeAssistant;

      card.setConfig(config);
      const data = (
        card as unknown as {
          _getPlacesData: (h: HomeAssistant, c: SeaTemperaturesCardConfig) => { name: string }[];
        }
      )._getPlacesData(hass, config);
      expect(data[0].name).toBe('Alive');
      expect(data[1].name).toBe('Dead');
      card.remove();
    });
  });

  describe('Accessibility', () => {
    it('exposes the place row as a keyboard-operable button', async () => {
      const card = new SeaTemperaturesCard();
      card.setConfig({
        type: 'custom:sea-temperatures-card',
        places: [{ device: 'device-1' }],
      } as unknown as SeaTemperaturesCardConfig);

      card.hass = {
        states: {
          'sensor.sea_temp_sensor': {
            entity_id: 'sensor.sea_temp_sensor',
            state: '21.0',
            last_updated: '2026-03-15T12:00:00.000Z',
            attributes: { unit_of_measurement: '°C' },
          },
        },
        entities: { 'sensor.sea_temp_sensor': { device_id: 'device-1' } },
        devices: { 'device-1': { id: 'device-1', name: 'Test Device' } },
        localize: (key: string) => key,
      } as unknown as HomeAssistant;

      document.body.appendChild(card);
      await card.updateComplete;

      const header = card.shadowRoot?.querySelector('.place-header') as HTMLElement;
      expect(header.getAttribute('role')).toBe('button');
      expect(header.getAttribute('tabindex')).toBe('0');
      expect(header.getAttribute('aria-label')).toContain('Test Device');

      let fired = 0;
      card.addEventListener('hass-more-info', () => fired++);
      header.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
      header.dispatchEvent(new KeyboardEvent('keydown', { key: ' ', bubbles: true }));
      header.dispatchEvent(new KeyboardEvent('keydown', { key: 'a', bubbles: true }));
      expect(fired).toBe(2);

      card.remove();
    });
  });

  describe('Locale', () => {
    it('renders numbers in the profile number format, not the interface language', async () => {
      const card = new SeaTemperaturesCard();
      card.setConfig({
        type: 'custom:sea-temperatures-card',
        places: ['sensor.beach'],
      } as unknown as SeaTemperaturesCardConfig);

      // English interface, German separators - a combination hass.language alone
      // cannot express.
      card.hass = {
        states: {
          'sensor.beach': {
            entity_id: 'sensor.beach',
            state: '21.5',
            last_updated: '2026-03-15T12:00:00.000Z',
            attributes: { unit_of_measurement: '°C', yesterday: '20.1' },
          },
        },
        entities: {},
        devices: {},
        language: 'en',
        locale: { language: 'en', number_format: 'decimal_comma', time_format: '24' },
        localize: (key: string) => key,
      } as unknown as HomeAssistant;

      document.body.appendChild(card);
      await card.updateComplete;

      expect(card.shadowRoot?.querySelector('.temp-value')?.textContent).toBe('21,5');
      expect(card.shadowRoot?.querySelector('.current-trend')?.textContent).toContain('1,4');

      card.remove();
    });
  });
  describe('Unresolvable places', () => {
    const hassWith = (states: Record<string, unknown>): HomeAssistant =>
      ({
        states,
        entities: {},
        devices: {},
        language: 'en',
        localize: (key: string) => key,
      }) as unknown as HomeAssistant;

    const renderCard = async (places: unknown[], states: Record<string, unknown>) => {
      const card = new SeaTemperaturesCard();
      card.setConfig({ type: 'custom:sea-temperatures-card', places } as unknown as SeaTemperaturesCardConfig);
      card.hass = hassWith(states);
      document.body.appendChild(card);
      await card.updateComplete;
      return card;
    };

    it('says an entity is missing instead of dropping the row', async () => {
      const card = await renderCard(['sensor.gone'], {});

      const warning = card.shadowRoot?.querySelector('.entity-warning');
      expect(warning?.textContent).toContain('sensor.gone');
      expect(card.shadowRoot?.querySelectorAll('.place-header').length).toBe(0);

      card.remove();
    });

    it('says an entity is from the wrong domain', async () => {
      const card = await renderCard(['light.kitchen'], {
        'light.kitchen': { entity_id: 'light.kitchen', state: 'on', attributes: {} },
      });

      expect(card.shadowRoot?.querySelector('.entity-warning')?.textContent).toContain('light.kitchen');
      expect(card.shadowRoot?.querySelector('.temp-unit')).toBeNull();

      card.remove();
    });

    it('never glues a unit onto a text state', async () => {
      const card = await renderCard(['sensor.text'], {
        'sensor.text': { entity_id: 'sensor.text', state: 'warm', attributes: { unit_of_measurement: '°C' } },
      });

      expect(card.shadowRoot?.textContent).not.toContain('warm°C');
      expect(card.shadowRoot?.querySelector('.entity-warning')).not.toBeNull();

      card.remove();
    });

    it('keeps showing a dash for a place that is only unavailable', async () => {
      const card = await renderCard(['sensor.offline'], {
        'sensor.offline': {
          entity_id: 'sensor.offline',
          state: 'unavailable',
          last_updated: '2026-03-15T12:00:00.000Z',
          attributes: { unit_of_measurement: '°C', friendly_name: 'Offline Beach' },
        },
      });

      expect(card.shadowRoot?.querySelector('.temp-value.unavailable')).not.toBeNull();
      expect(card.shadowRoot?.querySelector('.entity-warning')).toBeNull();

      card.remove();
    });

    it('explains an empty places list instead of rendering nothing', async () => {
      const card = await renderCard([], {});

      expect(card.shadowRoot?.querySelector('.entity-warning')).not.toBeNull();

      card.remove();
    });
  });

  describe('getStubConfig', () => {
    it('does not throw when Home Assistant has not been assigned yet', () => {
      expect(() => SeaTemperaturesCard.getStubConfig()).not.toThrow();
      expect(SeaTemperaturesCard.getStubConfig()).toEqual({ places: [] });
    });

    it('produces a config the card accepts', () => {
      const card = new SeaTemperaturesCard();
      const stub = SeaTemperaturesCard.getStubConfig();
      expect(() =>
        card.setConfig({ type: 'custom:sea-temperatures-card', ...stub } as unknown as SeaTemperaturesCardConfig),
      ).not.toThrow();
    });

    it('picks the first suitable sensor and writes nothing else', () => {
      const hass = {
        states: {
          'sensor.humidity': { entity_id: 'sensor.humidity', state: '55', attributes: {} },
          'sensor.beach': {
            entity_id: 'sensor.beach',
            state: '21.5',
            attributes: { unit_of_measurement: '°C', yesterday: 21 },
          },
          'sensor.other_beach': {
            entity_id: 'sensor.other_beach',
            state: '19.5',
            attributes: { unit_of_measurement: '°C', yesterday: 19 },
          },
        },
      } as unknown as HomeAssistant;

      // Only keys that differ from the defaults: nothing but the place itself.
      expect(SeaTemperaturesCard.getStubConfig(hass)).toEqual({ places: ['sensor.beach'] });
    });

    it('prefers an entity the picker offers over a scan of every state', () => {
      const hass = {
        states: {
          'sensor.beach': { entity_id: 'sensor.beach', state: '21.5', attributes: { yesterday: 21 } },
          'sensor.offered': { entity_id: 'sensor.offered', state: '18.5', attributes: { charts: {} } },
        },
      } as unknown as HomeAssistant;

      expect(SeaTemperaturesCard.getStubConfig(hass, ['sensor.offered'])).toEqual({ places: ['sensor.offered'] });
    });
  });

  describe('Card sizing', () => {
    const chartFor = (entityId: string) => ({
      last_thirty: {
        labels: ['2026-03-12', '2026-03-13', '2026-03-14'],
        series: [20.5, 21, 21.5],
        entityId,
      },
    });

    const sizedCard = (attributes: Record<string, unknown>, config: Record<string, unknown> = {}) => {
      const card = new SeaTemperaturesCard();
      card.setConfig({
        type: 'custom:sea-temperatures-card',
        places: ['sensor.beach'],
        ...config,
      } as unknown as SeaTemperaturesCardConfig);
      card.hass = {
        states: { 'sensor.beach': { entity_id: 'sensor.beach', state: '21.5', attributes } },
        entities: {},
        devices: {},
        language: 'en',
        localize: (key: string) => key,
      } as unknown as HomeAssistant;
      (card as unknown as { _fetchChartData: () => void })._fetchChartData();
      return card;
    };

    it('lets Home Assistant measure the height', () => {
      // The row count used to be `_contentHeight()` rounded up: a careful
      // estimate, but a second model of the card kept in step with the real one
      // by hand, and every part whose height changed had to be re-measured
      // here. Whatever the place carries, the grid now measures the card.
      const withChart = sizedCard({
        unit_of_measurement: '°C',
        yesterday: 21,
        charts: chartFor('sensor.beach'),
      });
      const withoutChart = sizedCard({ unit_of_measurement: '°C' });

      expect(withChart.getGridOptions().rows).toBe('auto');
      expect(withoutChart.getGridOptions().rows).toBe('auto');
    });

    it('asks for the full width and keeps a floor under the height', () => {
      const card = sizedCard({ unit_of_measurement: '°C', yesterday: 21 });
      const options = card.getGridOptions();

      expect(options.columns).toBe('full');
      expect(options.min_columns).toBe(4);
      expect(options.min_rows).toBe(2);
    });

    it('keeps getCardSize in step with the same content', () => {
      const bare = sizedCard({ unit_of_measurement: '°C' });
      const full = sizedCard({
        unit_of_measurement: '°C',
        yesterday: 21,
        charts: chartFor('sensor.beach'),
      });

      expect(bare.getCardSize()).toBeLessThan(full.getCardSize());
      expect(bare.getCardSize()).toBeGreaterThan(0);
    });

    it('still answers for a card with no places at all', () => {
      const card = new SeaTemperaturesCard();
      card.setConfig({ type: 'custom:sea-temperatures-card', places: [] } as unknown as SeaTemperaturesCardConfig);

      expect(card.getGridOptions().rows).toBe('auto');
      expect(card.getCardSize()).toBeGreaterThan(0);
    });
  });
});
