import { LitElement, TemplateResult, html, nothing, svg, unsafeCSS } from 'lit';
import { property, state } from 'lit/decorators.js';
import {
  HomeAssistant,
  LovelaceCard,
  LovelaceCardEditor,
  SeaTemperaturesCardConfig,
  LovelaceGridOptions,
} from './types.js';
import { localize } from './localize.js';
import { fireEvent } from './utils.js';
import { renderEntityWarning } from './entity-resolution.js';
import {
  BATHING_LEVELS,
  SeaReading,
  SeaTemperatureData,
  bathingLevel,
  computePlaces,
  fromCelsius,
  isSuitablePlace,
  isWaterTemperature,
  placeColor,
  toCelsius,
  trendColor,
  trendOf,
  waterColor,
} from './places.js';
import { formatDate, formatMonthDay, formatNumber, formatShortDateTime, isNumeric, parseDay } from './format.js';
import { scaleTime, scaleLinear, type ScaleLinear, type ScaleTime } from 'd3-scale';
import { line, area, curveMonotoneX, curveLinear, curveStepAfter } from 'd3-shape';
import { extent, bisector } from 'd3-array';
import styles from './styles/card.styles.scss';
import './launcher.js';

const ELEMENT_NAME = 'sea-temperatures-card';
const EDITOR_ELEMENT_NAME = `${ELEMENT_NAME}-editor`;

const MIN_GRID_ROWS = 2;

// Narrowest chart the card draws. Below it the chart scales down instead of
// forcing the card wider than its slot.
const CHART_MIN_WIDTH = 100;
// From this width on the chart is beside the values, whose column is as wide as in the stylesheet.
const SIDE_BY_SIDE = 440;
const VALUES_WIDTH = 220;
const DETAILS_GAP = 24;

// Heights of the card's parts, measured against a rendered card. They only have
// to be close: the grid rounds up to whole rows anyway.
const CARD_PADDING = 32; // .card-content, top and bottom
const CARD_HEADER_HEIGHT = 68; // ha-card's own title bar
const PLACE_HEADER_HEIGHT = 62; // name, timestamp and reading, plus its margin
const PLACE_VALUE_HEIGHT = 26; // a line of the list
const PLACE_BESIDE_HEIGHT = 158; // the chart beside the list
const PLACE_CHART_HEIGHT = 136; // 120px chart plus its margin
const PLACE_BATHING_HEIGHT = 59; // rating line, scale and its limits
const PLACE_ICE_HEIGHT = 40;
const PLACE_WARNING_HEIGHT = 40;
const PLACE_ROW_SEPARATION = 28; // row padding plus the flex gap between rows

const ONE_DIGIT: Intl.NumberFormatOptions = { minimumFractionDigits: 1, maximumFractionDigits: 1 };

const VALUE_ICONS: Record<string, string> = {
  'card.yesterday': 'mdi:calendar-arrow-left',
  'card.last_week': 'mdi:calendar-week',
  'card.average_avg': 'mdi:chart-bell-curve',
  'card.month_avg': 'mdi:chart-bell-curve',
  'card.air': 'mdi:thermometer',
  'card.waves': 'mdi:waves',
  'card.current': 'mdi:waves-arrow-right',
};

const CHART_STOPS = 9;
/** The curve on that fill: darker on a light card and lighter on a dark one, as the text colour is. */
const lineColor = (celsius: number): string =>
  `color-mix(in srgb, ${waterColor(celsius)} 65%, var(--primary-text-color))`;

/** End of the bathing scale in °C. */
const BATHING_SCALE_MAX = 32;

interface HistoryPoint {
  date: Date;
  value: number;
}

declare global {
  interface Window {
    customCards?: {
      type: string;
      name: string;
      description: string;
      documentationURL: string;
      preview?: boolean;
      getEntitySuggestion?: (hass: HomeAssistant, entityId: string) => { config: Record<string, unknown> } | null;
    }[];
  }
}

export class SeaTemperaturesCard extends LitElement implements LovelaceCard {
  @property({ attribute: false }) public hass!: HomeAssistant;
  @state() private _config!: SeaTemperaturesCardConfig;
  @state() private _chartData: Record<string, HistoryPoint[]> = {}; // entity_id -> history points
  @state() private _chartWidth = 400;
  private _resizeObserver?: ResizeObserver;
  /** Last seen `charts` attribute object per entity, to detect coordinator refreshes. */
  private _chartSources: Record<string, unknown> = {};
  /** Memo for _getPlacesData, keyed on the hass sub-objects it reads. */
  private _placesMemo?: {
    states: unknown;
    entities: unknown;
    devices: unknown;
    config: unknown;
    places: SeaTemperatureData[];
  };

  public setConfig(config: SeaTemperaturesCardConfig): void {
    if (!config || !Array.isArray(config.places)) {
      // Home Assistant calls setConfig() before assigning `hass`, so there is no
      // language to localize into here and the thrown string is English by necessity.
      throw new Error('You need to define at least one place.');
    }
    // An empty list is not an error: the card picker previews a stub config on an
    // instance that may have no place to suggest, and throwing there paints a red
    // error tile where the preview belongs. render() explains the emptiness instead.
    this._config = {
      show_last_updated: true,
      show_trend: true,
      show_stats: true,
      show_chart: true,
      show_country: false,
      show_bathing: false,
      show_sea_state: true,
      trend: 'yesterday',
      chart_smoothing: 'smooth',
      ...config,
    };
    // Fetching will happen in updated() when hass is available
  }

  public connectedCallback(): void {
    super.connectedCallback();
    this._resizeObserver = new ResizeObserver((entries) => {
      for (const entry of entries) {
        if (entry.contentRect.width > 0) {
          const newWidth = Math.max(CHART_MIN_WIDTH, entry.contentRect.width - 32); // 32px is the card padding
          if (this._chartWidth !== newWidth) {
            this._chartWidth = newWidth;
          }
        }
      }
    });
    this._resizeObserver.observe(this);
  }

  public disconnectedCallback(): void {
    super.disconnectedCallback();
    this._resizeObserver?.disconnect();
  }

  public static async getConfigElement(): Promise<LovelaceCardEditor> {
    await import('./editor.js');
    return document.createElement(EDITOR_ELEMENT_NAME) as LovelaceCardEditor;
  }

  /**
   * The config the card picker previews and drops into a new card.
   *
   * Home Assistant may call this before `hass` exists, so it must not touch it
   * blindly, and it deliberately writes no key whose value is already the
   * default - a stub full of defaults freezes them into the user's config.
   */
  public static getStubConfig(hass?: HomeAssistant, entities?: string[]): Record<string, unknown> {
    const candidates = [...(entities ?? []), ...Object.keys(hass?.states ?? {})];
    const place = candidates.find((entityId) => isSuitablePlace(hass, entityId));
    return { places: place ? [place] : [] };
  }

  public getCardSize(): number {
    // Masonry counts ~50px rows.
    return Math.max(1, Math.ceil(this._contentHeight() / 50));
  }

  /**
   * Sizing for sections dashboards.
   *
   * `rows: 'auto'` rather than `_contentHeight()` rounded up to whole rows.
   * That estimate was careful - it stopped counting parts the card was not
   * going to draw - but it was still a second model of the card kept in step
   * with the first by hand, and every part whose height changed had to be
   * measured again here. Home Assistant measures the rendered card instead,
   * which cannot drift and costs nothing to maintain. `_contentHeight()` stays
   * for `getCardSize()`, which masonry needs and which has no auto.
   */
  public getGridOptions(): LovelaceGridOptions {
    return { columns: 'full', min_columns: 4, rows: 'auto', min_rows: MIN_GRID_ROWS };
  }

  /**
   * The height the card will actually paint, in CSS pixels.
   *
   * Counting whole grid rows per switched-on option overstated the card badly:
   * a place whose sensor carries no `charts` attribute still paid for three
   * chart rows and left a gap of over 160px below the content. Measuring the
   * parts that will really render keeps the reserved space close to the truth.
   */
  private _contentHeight(): number {
    const config = this._config;
    if (!config) return CARD_PADDING + PLACE_HEADER_HEIGHT;

    // Before `hass` arrives there is nothing to inspect, so fall back to the
    // configured length and assume every part renders.
    const places = this.hass ? this._getPlacesData(this.hass, config) : undefined;
    const count = Math.max(places?.length ?? config.places?.length ?? 1, 1);

    let height = CARD_PADDING;
    if (config.title) height += CARD_HEADER_HEIGHT;

    for (let index = 0; index < count; index++) {
      const place = places?.[index];
      if (index > 0) height += PLACE_ROW_SEPARATION;

      if (place?.problem) {
        height += PLACE_WARNING_HEIGHT;
        continue;
      }

      height += PLACE_HEADER_HEIGHT;
      if (config.show_bathing && !place?.unavailable) height += PLACE_BATHING_HEIGHT;
      if (place?.ice && !config.show_bathing) height += PLACE_ICE_HEIGHT;
      const sea =
        config.show_sea_state !== false ? [place?.air, place?.waves, place?.current].filter(Boolean).length : 0;
      const stats = config.show_stats !== false && this._hasStats(place) ? 3 : 0;
      const values = (stats + sea) * PLACE_VALUE_HEIGHT;
      const chart = config.show_chart !== false && this._hasChart(place) ? PLACE_CHART_HEIGHT : 0;
      height += values && chart && this._chartWidth >= SIDE_BY_SIDE ? PLACE_BESIDE_HEIGHT : values + chart;
    }

    return height;
  }

  /** The stats grid collapses when a place has none of the three values. */
  private _hasStats(place?: SeaTemperatureData): boolean {
    if (!place) return true;
    return (
      [place.yesterday, place.last_week, place.average_avg].some((value) => value !== undefined) ||
      this._hasChart(place)
    );
  }

  /**
   * _renderChart draws nothing below two points.
   *
   * Home Assistant asks for the grid options once, before the first render has
   * parsed the series, so this reads the attribute rather than waiting for
   * _chartData - otherwise every card would be sized as if it had no chart.
   */
  private _hasChart(place?: SeaTemperatureData): boolean {
    if (!place) return true;

    const parsed = this._chartData[place.entity_id];
    if (parsed) return parsed.length >= 2;

    const charts = this.hass?.states[place.entity_id]?.attributes?.charts as
      { last_thirty?: { labels?: unknown[] } } | undefined;
    return (charts?.last_thirty?.labels?.length ?? 0) >= 2;
  }

  private _getPlacesData(hass: HomeAssistant, config: SeaTemperaturesCardConfig): SeaTemperatureData[] {
    // shouldUpdate() calls this on every state change in the whole instance, and a
    // device-id place scans every entity, so reuse the result while the inputs are identical.
    const memo = this._placesMemo;
    if (
      memo &&
      memo.states === hass.states &&
      memo.entities === hass.entities &&
      memo.devices === hass.devices &&
      memo.config === config
    ) {
      return memo.places;
    }

    const places = computePlaces(hass, config);
    this._placesMemo = {
      states: hass.states,
      entities: hass.entities,
      devices: hass.devices,
      config,
      places,
    };
    return places;
  }

  protected willUpdate(): void {
    // The coordinator refreshes every couple of hours and places can be added at any
    // time, so rebuild the series whenever a `charts` attribute object is replaced.
    // Assigning _chartData here folds the result into the current render cycle.
    if (this.hass && this._config && this._chartSourcesChanged()) {
      this._fetchChartData();
    }
  }

  /** True when any configured place has a `charts` attribute we have not processed yet. */
  private _chartSourcesChanged(): boolean {
    if (!this._config?.places) return false;
    const places = this._getPlacesData(this.hass, this._config);
    if (places.length === 0) return false;

    if (places.some((p) => this._chartSources[p.entity_id] !== this.hass.states[p.entity_id]?.attributes?.charts)) {
      return true;
    }
    // A removed place should drop out of the cache too.
    return Object.keys(this._chartSources).some((entityId) => !places.some((p) => p.entity_id === entityId));
  }

  protected shouldUpdate(changedProperties: Map<string | number | symbol, unknown>): boolean {
    if (changedProperties.has('_config')) return true;
    const oldHass = changedProperties.get('hass') as HomeAssistant | undefined;
    if (oldHass) {
      const places = this._getPlacesData(this.hass, this._config);
      const hasChanged = places.some((p) =>
        [p.entity_id, ...(p.sea_entities ?? [])].some((id) => oldHass.states[id] !== this.hass.states[id]),
      );
      return (
        hasChanged ||
        oldHass.language !== this.hass.language ||
        // Number format, display precision and device names: the card shows all three.
        oldHass.locale !== this.hass.locale ||
        oldHass.entities !== this.hass.entities ||
        oldHass.devices !== this.hass.devices ||
        changedProperties.has('_chartData') ||
        changedProperties.has('_chartWidth') ||
        this._chartSourcesChanged()
      );
    }
    return true;
  }

  /**
   * Parses a chart label into a calendar date.
   *
   * The integration emits ISO `YYYY-MM-DD`. Older payloads cached in a restored state
   * may still carry `MM-DD`, so the year is inferred for those as a fallback.
   */
  private _parseChartLabel(label: string, now: Date): Date | undefined {
    const parts = String(label).split('-');

    if (parts.length === 3) {
      const [year, month, day] = parts.map((part) => parseInt(part, 10));
      if (isNaN(year) || isNaN(month) || isNaN(day)) return undefined;
      return new Date(year, month - 1, day);
    }

    if (parts.length === 2) {
      const month = parseInt(parts[0], 10);
      const day = parseInt(parts[1], 10);
      if (isNaN(month) || isNaN(day)) return undefined;

      // Legacy labels carry no year: pick the most recent occurrence that is not
      // in the future, which is correct for a trailing 30-day window.
      const candidate = new Date(now.getFullYear(), month - 1, day);
      if (candidate.getTime() > now.getTime()) {
        candidate.setFullYear(candidate.getFullYear() - 1);
      }
      return candidate;
    }

    return undefined;
  }

  private _fetchChartData(): void {
    if (!this.hass || !this._config.places) return;
    const places = this._getPlacesData(this.hass, this._config);

    const chartData: Record<string, HistoryPoint[]> = {};
    const chartSources: Record<string, unknown> = {};
    const now = new Date();

    places.forEach(({ entity_id: entityId }) => {
      const entity = this.hass?.states[entityId];
      const charts = entity?.attributes?.charts as
        { last_thirty?: { labels?: string[]; series?: (number | string)[] } } | undefined;

      // Record the source even when unusable, so we do not reparse it every tick.
      chartSources[entityId] = entity?.attributes?.charts;

      const labels = charts?.last_thirty?.labels;
      const series = charts?.last_thirty?.series;
      if (!Array.isArray(labels) || !Array.isArray(series) || labels.length !== series.length) return;

      const points = labels
        .map((label, index) => {
          const date = this._parseChartLabel(label, now);
          if (!date) return undefined;

          const value = fromCelsius(parseFloat(String(series[index])), entity?.attributes?.unit_of_measurement);
          if (isNaN(value)) return undefined;

          return { date, value };
        })
        .filter((point): point is HistoryPoint => point !== undefined)
        .sort((a, b) => a.date.getTime() - b.date.getTime());

      if (points.length > 0) chartData[entityId] = points;
    });

    this._chartSources = chartSources;
    this._chartData = chartData;
  }

  private _handleHeaderKeydown(e: KeyboardEvent, entityId: string): void {
    if (e.key !== 'Enter' && e.key !== ' ') return;
    e.preventDefault();
    this._handleMoreInfo(entityId);
  }

  /** Screen-reader summary for a place row. */
  private _placeAriaLabel(place: SeaTemperatureData): string {
    const parts = [place.name];
    if (place.lake) parts.push(place.lake);
    if (place.country) parts.push(place.country);
    parts.push(place.unavailable ? place.temperature : `${place.temperature}${place.unit ?? ''}`);
    return parts.join(', ');
  }

  /** Screen-reader summary for the 30-day chart, which is otherwise invisible to AT. */
  private _chartAriaLabel(place: SeaTemperatureData, data: HistoryPoint[]): string {
    const values = data.map((p) => p.value);
    const unit = place.unit ?? '';
    const format = (v: number) => `${formatNumber(v, this.hass, ONE_DIGIT)}${unit}`;
    return [
      place.name,
      localize(this.hass, 'card.chart_description'),
      `${localize(this.hass, 'card.min')} ${format(Math.min(...values))}`,
      `${localize(this.hass, 'card.max')} ${format(Math.max(...values))}`,
    ].join(', ');
  }

  private _handleMoreInfo(entityId: string): void {
    fireEvent(this, 'hass-more-info', { entityId });
  }

  private _renderTrend(place: SeaTemperatureData): TemplateResult | typeof nothing {
    const trend = this._config.show_trend ? trendOf(place, this._config.trend) : undefined;
    if (!trend) return nothing;
    const { delta, reference } = trend;
    const [icon, sign] = delta > 0 ? ['↑', '+'] : delta < 0 ? ['↓', '-'] : ['→', ''];
    const label = localize(this.hass, 'card.compared_with', { reference: localize(this.hass, reference) });
    const color = trendColor(delta, this._config.trend);
    return html`<div class="current-trend" title=${label} style=${color ? `color: ${color}` : nothing}>
      ${icon} ${sign}${formatNumber(Math.abs(delta), this.hass, ONE_DIGIT)}${place.unit}
    </div>`;
  }

  protected render(): TemplateResult {
    if (!this._config || !this.hass) return html``;

    const places = this._getPlacesData(this.hass, this._config);
    const isNarrow = this._chartWidth < 360;

    return html`
      <ha-card .header=${this._config.title} tabindex="0" class="${isNarrow ? 'narrow' : ''}">
        <div class="card-content">
          ${
            places.length === 0
              ? html`<div class="entity-warning" role="status">
                  <ha-icon icon="mdi:water-off-outline"></ha-icon>
                  <span>${localize(this.hass, 'common.errors.no_places')}</span>
                </div>`
              : ''
          }
          ${places.map((place) =>
            place.problem
              ? html`<div class="place-row">${renderEntityWarning(this.hass, place.problem, place.entity_id)}</div>`
              : html`
                  <div class="place-row">
                    <div
                      class="place-header"
                      role="button"
                      tabindex="0"
                      aria-label=${this._placeAriaLabel(place)}
                      @click=${() => this._handleMoreInfo(place.entity_id)}
                      @keydown=${(e: KeyboardEvent) => this._handleHeaderKeydown(e, place.entity_id)}
                    >
                      <div class="place-info">
                        <div class="place-name-container">
                          <span class="place-name">${place.name}</span>
                          ${
                            place.lake || place.country
                              ? html`<span class="place-country"
                                  >${[place.lake, place.country].filter(Boolean).join(', ')}</span
                                >`
                              : ''
                          }
                        </div>
                        ${
                          this._config.show_last_updated
                            ? html`<div class="last-updated">${this._lastUpdatedText(place)}</div>`
                            : ''
                        }
                      </div>
                      <div class="current-temp">
                        ${
                          place.unavailable
                            ? html`<span class="temp-value unavailable" title=${place.temperature}>&mdash;</span>`
                            : html`<span class="temp-value" style=${this._ratingColor(place)}
                                  >${
                                    isNumeric(place.temperature)
                                      ? formatNumber(
                                          Number(place.temperature),
                                          this.hass,
                                          this._precisionOptions(place.entity_id),
                                        )
                                      : place.temperature
                                  }</span
                                >
                                ${
                                  // A unit belongs to a reading, not to a word: appending
                                  // one to a text state produced "warm°C".
                                  isNumeric(place.temperature) ? html`<span class="temp-unit">${place.unit}</span>` : ''
                                }
                                ${this._renderTrend(place)}`
                        }
                      </div>
                    </div>

                    ${this._config.show_bathing ? this._renderBathing(place) : ''}
                    ${
                      place.ice && !this._config.show_bathing
                        ? html`<div class="ice">
                            <ha-icon icon="mdi:snowflake"></ha-icon>${localize(this.hass, 'card.ice_hint')}
                          </div>`
                        : ''
                    }
                    ${this._renderDetails(place)}
                  </div>
                `,
          )}
        </div>
      </ha-card>
    `;
  }

  /**
   * The measurement date the site reported, falling back to the state's write time.
   * `last_updated` is reset by every restart, so it says nothing about the reading.
   */
  private _lastUpdatedText(place: SeaTemperatureData): string {
    if (place.unavailable) return localize(this.hass, 'launcher.no_data');
    const date = parseDay(place.date);
    if (date) {
      const day = formatDate(date, this.hass);
      return place.source ? `${day} · ${place.source}` : day;
    }
    const state = this.hass.states[place.entity_id];
    return state ? formatShortDateTime(new Date(state.last_updated), this.hass) : '';
  }

  /** Intl options for the precision the user chose for the entity in HA; the data are not finer than a tenth. */
  private _precisionOptions(entityId: string): Intl.NumberFormatOptions {
    const precision = this.hass.entities?.[entityId]?.display_precision;
    if (typeof precision !== 'number' || precision < 0 || precision > 20) return ONE_DIGIT;
    return { minimumFractionDigits: precision, maximumFractionDigits: precision };
  }

  /** The list of values and the chart: one below the other, or side by side where the card is wide enough. */
  private _renderDetails(place: SeaTemperatureData): TemplateResult {
    const values = this._renderValues(place);
    const hasChart = this._config.show_chart !== false && (this._chartData[place.entity_id]?.length ?? 0) >= 2;
    const beside = hasChart && values !== nothing && this._chartWidth >= SIDE_BY_SIDE;
    return html`<div class="details ${beside ? 'beside' : ''}">
      ${values}
      ${hasChart ? this._renderChart(place, beside ? this._chartWidth - VALUES_WIDTH - DETAILS_GAP : this._chartWidth, beside ? 150 : 120) : nothing}
    </div>`;
  }

  /** Everything with a name and a value: the temperatures to compare with, then the air and the sea as they are now. */
  private _renderValues(place: SeaTemperatureData): TemplateResult | typeof nothing {
    const { yesterday, last_week: lastWeek } = place;
    const reference = this._reference(place);
    const stats = this._config.show_stats !== false && [yesterday, lastWeek, reference.avg].some(Boolean);
    const { air, waves, current } = this._config.show_sea_state !== false ? place : {};
    if (!stats && !air && !waves && !current) return nothing;
    return html`<div class="values">
      ${
        stats
          ? html`${this._renderStat(place, 'card.yesterday', yesterday)}
            ${this._renderStat(place, 'card.last_week', lastWeek)}
            ${this._renderStat(place, reference.label, reference.avg)}`
          : nothing
      }
      ${air ? this._renderSeaReading('air', air) : nothing} ${waves ? this._renderSeaReading('waves', waves) : nothing}
      ${current ? this._renderSeaReading('current', current) : nothing}
    </div>`;
  }

  /** Every value has an icon, or none would: a list with some of them looks unfinished. */
  private _renderLabel(key: string): TemplateResult {
    return html`<span class="value-label"
      ><ha-icon icon=${VALUE_ICONS[key]}></ha-icon>${localize(this.hass, key)}</span
    >`;
  }

  /** The value and an arrow the way the water moves, which is in words for a screen reader and as a tooltip. */
  private _renderSeaReading(
    kind: 'air' | 'waves' | 'current',
    { value, unit, direction, time }: SeaReading,
  ): TemplateResult {
    let arrow: TemplateResult | typeof nothing = nothing;
    // Still water goes nowhere, whatever the model says.
    if (direction !== undefined && value >= 0.05) {
      const point = ['n', 'ne', 'e', 'se', 's', 'sw', 'w', 'nw'][Math.round(direction / 45) % 8];
      const label = localize(this.hass, `card.${kind}_direction.${point}`);
      // Waves are named after where they come from, a current after where it goes.
      const heading = kind === 'waves' ? direction + 180 : direction;
      arrow = html`<ha-icon
        icon="mdi:navigation"
        role="img"
        aria-label=${label}
        title=${label}
        style="rotate: ${heading}deg"
      ></ha-icon>`;
    }
    return html`<div class="value-item sea" title=${time ? formatShortDateTime(new Date(time), this.hass) : nothing}>
      ${this._renderLabel(`card.${kind}`)}
      <span class="value">${arrow}${formatNumber(value, this.hass, ONE_DIGIT)}${kind === 'air' ? '' : ' '}${unit}</span>
    </div>`;
  }

  /** The reading in the colour of the water, as in the chart and the small card: a theme's blue would make warm water look cold. */
  private _ratingColor(place: SeaTemperatureData): string | typeof nothing {
    const color = placeColor(place);
    return color ? `color: color-mix(in srgb, ${color} 50%, var(--primary-text-color))` : nothing;
  }

  /** How the water feels for a swim, as a rating and a marker on a scale. */
  private _renderBathing(place: SeaTemperatureData): TemplateResult {
    if (!isNumeric(place.temperature)) return html``;

    const celsius = toCelsius(Number(place.temperature), place.unit);
    const level = bathingLevel(place)!.key;
    const position = (degrees: number) =>
      `${(Math.min(Math.max(degrees / BATHING_SCALE_MAX, 0), 1) * 100).toFixed(1)}%`;
    const limits = BATHING_LEVELS.map(({ from }) => from).filter(Number.isFinite);
    // Each colour from its own limit to the next one.
    const colors = [...BATHING_LEVELS].reverse();
    const scale = `linear-gradient(to right, ${colors
      .map(({ from, color }, index) => `${color} ${position(from)} ${position(colors[index + 1]?.from ?? Infinity)}`)
      .join(', ')})`;

    return html`
      <div class="bathing">
        <div>
          <span class="bathing-level"
            >${localize(this.hass, place.ice ? 'card.ice_hint' : `card.bathing.${level}`)}</span
          >
          <span class="bathing-hint">${localize(this.hass, `card.bathing.${level}_hint`)}</span>
        </div>
        <div class="bathing-scale" aria-hidden="true" style="background: ${scale}">
          ${
            place.ice
              ? html`<div class="ice-marker" style="left: max(12px, ${position(celsius)})">
                  <ha-icon icon="mdi:snowflake"></ha-icon>
                </div>`
              : html`<div class="bathing-marker" style="left: ${position(celsius)}"></div>`
          }
          ${limits.map(
            (limit) =>
              html`<span class="bathing-limit" style="left: ${position(limit)}"
                >${Math.round(fromCelsius(limit, place.unit))}°</span
              >`,
          )}
        </div>
      </div>
    `;
  }

  /** Low, high and mean of this day in the last 10 years or, without that history, of the last 30 days. */
  private _reference(place: SeaTemperatureData): { label: string; min?: string; max?: string; avg?: string } {
    const { average_min: min, average_max: max, average_avg: avg } = place;
    if (avg !== undefined) return { label: 'card.average_avg', min, max, avg };
    const values = (this._chartData[place.entity_id] ?? []).map(({ value }) => value);
    if (values.length < 2) return { label: 'card.month_avg' };
    const [low, high] = [Math.min(...values), Math.max(...values)];
    return {
      label: 'card.month_avg',
      // One line is enough when nothing changed.
      ...(low < high ? { min: String(low), max: String(high) } : {}),
      avg: place.month_avg,
    };
  }

  private _renderStat(place: SeaTemperatureData, label: string, value?: string): TemplateResult {
    if (!value || value === 'unknown' || value === 'unavailable') return html``;
    const numVal = Number(value);
    const isNumericValue = !isNaN(numVal);
    const formattedVal = isNumericValue
      ? formatNumber(numVal, this.hass, this._precisionOptions(place.entity_id))
      : value;

    return html`
      <div class="value-item">
        ${this._renderLabel(label)}
        <span class="value">${formattedVal}${isNumericValue ? place.unit : ''}</span>
      </div>
    `;
  }

  private _renderChart(place: SeaTemperatureData, width: number, height: number): TemplateResult {
    const data = this._chartData[place.entity_id];
    return html`
      <div class="chart-container" style="height: ${height}px">
        <svg
          viewBox="0 0 ${width} ${height}"
          preserveAspectRatio="xMidYMid meet"
          id="chart-${place.entity_id.replace(/\./g, '-')}"
          role="img"
          aria-label=${this._chartAriaLabel(place, data)}
        >
          ${this._drawChart(place.entity_id, data, place, width, height)}
        </svg>
      </div>
    `;
  }

  private _handlePointerMove(
    e: PointerEvent,
    entityId: string,
    data: HistoryPoint[],
    x: ScaleTime<number, number>,
    y: ScaleLinear<number, number>,
    unit: string,
  ) {
    // For touch/pen, pointermove only matters while the surface is pressed; a mouse
    // has no buttons held while hovering, so let it through unconditionally.
    if (e.pointerType !== 'mouse' && e.type === 'pointermove' && e.buttons === 0) return;

    const svgNode = (e.currentTarget as SVGRectElement).ownerSVGElement;
    if (!svgNode) return;

    const pt = svgNode.createSVGPoint();
    pt.x = e.clientX;
    pt.y = e.clientY;
    const ctm = svgNode.getScreenCTM();
    if (!ctm) return;

    const svgP = pt.matrixTransform(ctm.inverse());
    const date = x.invert(svgP.x);

    const bisectDate = bisector<HistoryPoint, Date>((d) => d.date).left;
    const index = bisectDate(data, date, 1);
    const d0 = data[index - 1];
    const d1 = data[index];

    let closestPoint = d0;
    if (d0 && d1) {
      closestPoint = date.getTime() - d0.date.getTime() > d1.date.getTime() - date.getTime() ? d1 : d0;
    } else if (d1) {
      closestPoint = d1;
    }

    if (!closestPoint) return;

    const hoverGroup = svgNode.querySelector(`.hover-group`) as SVGGElement | null;
    if (!hoverGroup) return;

    hoverGroup.style.opacity = '1';

    const hx = x(closestPoint.date);
    const hy = y(closestPoint.value);

    const hoverLine = hoverGroup.querySelector('.hover-line') as SVGLineElement;
    hoverLine.setAttribute('x1', String(hx));
    hoverLine.setAttribute('x2', String(hx));

    const hoverPoint = hoverGroup.querySelector('.hover-point') as SVGCircleElement;
    hoverPoint.setAttribute('cx', String(hx));
    hoverPoint.setAttribute('cy', String(hy));
    hoverPoint.style.stroke = lineColor(toCelsius(closestPoint.value, unit));

    const bg = hoverGroup.querySelector('.hover-tooltip-bg') as SVGRectElement;
    const textVal = hoverGroup.querySelector('.hover-tooltip-text') as SVGTextElement;
    const textDate = hoverGroup.querySelector('.hover-tooltip-date') as SVGTextElement;

    const tooltipBgWidth = 70;

    // Within the plot: beyond it are the labels of the reference lines.
    const tooltipRectX = Math.max(0, Math.min(hx - tooltipBgWidth / 2, x.range()[1] - tooltipBgWidth));

    // The text should always be exactly in the center of the background rect
    const tooltipX = tooltipRectX + tooltipBgWidth / 2;
    const textAnchor = 'middle';

    // Above the point, or below it where there is no room: never on it.
    const tooltipY = hy >= 36 ? hy - 36 : hy + 10;
    const textLine1Y = tooltipY + 11;
    const textLine2Y = tooltipY + 23;

    bg.setAttribute('x', String(tooltipRectX));
    bg.setAttribute('y', String(tooltipY));

    textVal.setAttribute('x', String(tooltipX));
    textVal.setAttribute('y', String(textLine1Y));
    textVal.setAttribute('text-anchor', textAnchor);
    const formattedVal = formatNumber(closestPoint.value, this.hass, this._precisionOptions(entityId));
    textVal.textContent = `${formattedVal}${unit}`;

    textDate.setAttribute('x', String(tooltipX));
    textDate.setAttribute('y', String(textLine2Y));
    textDate.setAttribute('text-anchor', textAnchor);
    textDate.textContent = formatMonthDay(closestPoint.date, this.hass);
  }

  private _handlePointerLeave(e: PointerEvent) {
    const svgNode = (e.currentTarget as SVGRectElement).ownerSVGElement;
    if (!svgNode) return;
    const hoverGroup = svgNode.querySelector(`.hover-group`) as SVGGElement | null;
    if (hoverGroup) {
      hoverGroup.style.opacity = '0';
    }
  }

  private _drawChart(
    entityId: string,
    data: HistoryPoint[],
    place: SeaTemperatureData,
    width: number,
    height: number,
  ): TemplateResult {
    const isNarrow = width < 360;
    const margin = {
      top: 15,
      right: isNarrow ? 48 : 65,
      bottom: 25,
      left: 10,
    };

    const x = scaleTime()
      .domain(extent(data, (d) => d.date) as [Date, Date])
      .range([margin.left, width - margin.right]);

    const allValues = [...data.map((d) => d.value)];
    const reference = this._reference(place);
    if (reference.min) allValues.push(parseFloat(reference.min));
    if (reference.max) allValues.push(parseFloat(reference.max));
    const finalYExtent = extent(allValues) as [number, number];
    const padding = (finalYExtent[1] - finalYExtent[0]) * 0.1 || 1;

    const y = scaleLinear()
      .domain([finalYExtent[0] - padding, finalYExtent[1] + padding])
      .range([height - margin.bottom, margin.top]);

    let curveType = curveMonotoneX;
    if (this._config.chart_smoothing === 'linear') curveType = curveLinear;
    if (this._config.chart_smoothing === 'step') curveType = curveStepAfter;

    const lineGen = line<HistoryPoint>()
      .x((d) => x(d.date))
      .y((d) => y(d.value))
      .curve(curveType);

    // The colour is that of the temperature at each height, so that water of 3 °C is never red.
    const levels = Array.from({ length: CHART_STOPS }, (_, index) => {
      const share = index / (CHART_STOPS - 1);
      const temperature = y.invert(margin.top + share * (height - margin.top - margin.bottom));
      return { share, celsius: toCelsius(temperature, place.unit) };
    });
    const gradient = (id: string, stops: unknown) =>
      svg`<linearGradient
        id="${id}-${entityId.replace(/\./g, '-')}"
        gradientUnits="userSpaceOnUse"
        x1="0"
        x2="0"
        y1="${margin.top}"
        y2="${height - margin.bottom}"
      >${stops}</linearGradient>`;
    const areaGen = area<HistoryPoint>()
      .x((d) => x(d.date))
      .y0(height - margin.bottom)
      .y1((d) => y(d.value))
      .curve(curveType);

    // The mean can be close to the low or high; its label then moves off theirs. Without room
    // between them it is left out: the statistics have it as well.
    const highest = y(parseFloat(reference.max ?? '')) + 10;
    const lowest = y(parseFloat(reference.min ?? '')) - 10;
    const labelY = (yPos: number, className?: string) =>
      className === 'avg' && highest <= lowest ? Math.min(lowest, Math.max(highest, yPos)) : yPos;
    const hasRoom = (className?: string) => className !== 'avg' || !(highest > lowest);

    const renderRefLine = (val?: string, className?: string, label?: string) => {
      if (!val) return null;
      const v = parseFloat(val);
      if (isNaN(v)) return null;
      const yPos = y(v);
      const unitStr = place.unit || '°C';
      const value = formatNumber(v, this.hass, { minimumFractionDigits: 1, maximumFractionDigits: 1 });
      const displayText =
        label && hasRoom(className) ? (isNarrow ? `${value}${unitStr}` : `${label} ${value}${unitStr}`) : '';
      return svg`
        <line
          class="ref-line ${className}"
          x1="${margin.left}"
          x2="${width - margin.right}"
          y1="${yPos}"
          y2="${yPos}"
        ></line>
        ${displayText ? svg`<text class="ref-label ${className}" x="${width - margin.right + 4}" y="${labelY(yPos, className)}" text-anchor="start">${displayText}</text>` : ''}
      `;
    };

    const formatDate = (d: Date) => formatMonthDay(d, this.hass);
    const startDate = x.domain()[0];
    const endDate = x.domain()[1];

    // Now Dot
    const lastPoint = data[data.length - 1];
    const nowDot = lastPoint
      ? svg`
      <circle
        class="now-dot"
        cx="${x(lastPoint.date)}"
        cy="${y(lastPoint.value)}"
        r="3"
        style="fill: ${lineColor(toCelsius(lastPoint.value, place.unit))}"
      ></circle>
    `
      : '';

    // Extrema points
    const minPoint = data.reduce((min, p) => (p.value < min.value ? p : min), data[0]);
    const maxPoint = data.reduce((max, p) => (p.value > max.value ? p : max), data[0]);

    const unitStr = place.unit || '°C';

    const hoverElements = svg`
      <g class="hover-group" style="opacity: 0;">
        <line class="hover-line" x1="0" x2="0" y1="${margin.top}" y2="${height - margin.bottom}"></line>
        <circle class="hover-point" cx="0" cy="0" r="4"></circle>
        <rect class="hover-tooltip-bg" x="0" y="0" width="70" height="28" rx="4"></rect>
        <text class="hover-tooltip-text" x="0" y="0" text-anchor="middle"></text>
        <text class="hover-tooltip-date" x="0" y="0" text-anchor="middle"></text>
      </g>
    `;

    return svg`
      <defs>
        ${gradient(
          'gradient',
          levels.map(
            ({ share, celsius }) =>
              svg`<stop offset="${share * 100}%" stop-color="${waterColor(celsius)}" stop-opacity="${0.7 - 0.5 * share}"></stop>`,
          ),
        )}
        ${gradient(
          'line',
          levels.map(
            ({ share, celsius }) =>
              svg`<stop offset="${share * 100}%" style="stop-color: ${lineColor(celsius)}"></stop>`,
          ),
        )}
      </defs>
      <text class="axis-label start" x="${margin.left}" y="${height - 5}">${formatDate(startDate)}</text>
      <text class="axis-label end" x="${width - margin.right}" y="${height - 5}" text-anchor="end">${formatDate(endDate)}</text>

      <path class="chart-area" d="${areaGen(data) || ''}" fill="url(#gradient-${entityId.replace(/\./g, '-')})"></path>
      <path
        class="chart-line"
        d="${lineGen(data) || ''}"
        fill="none"
        stroke="url(#line-${entityId.replace(/\./g, '-')})"
        stroke-width="2"
      ></path>

      ${renderRefLine(reference.min, 'min', localize(this.hass, 'card.min'))}
      ${renderRefLine(reference.max, 'max', localize(this.hass, 'card.max'))}
      ${renderRefLine(reference.avg, 'avg', localize(this.hass, 'card.avg'))}

      ${minPoint ? svg`<circle class="extrema-dot" cx="${x(minPoint.date)}" cy="${y(minPoint.value)}" r="3" style="stroke: ${lineColor(toCelsius(minPoint.value, place.unit))}"></circle>` : ''}
      ${maxPoint ? svg`<circle class="extrema-dot" cx="${x(maxPoint.date)}" cy="${y(maxPoint.value)}" r="3" style="stroke: ${lineColor(toCelsius(maxPoint.value, place.unit))}"></circle>` : ''}

      ${nowDot}
      ${hoverElements}

      <rect
        class="hover-overlay"
        x="${margin.left}"
        y="${margin.top}"
        width="${width - margin.left - margin.right}"
        height="${height - margin.top - margin.bottom}"
        fill="transparent"
        @pointerdown="${(e: PointerEvent) => this._handlePointerMove(e, entityId, data, x, y, unitStr)}"
        @pointermove="${(e: PointerEvent) => this._handlePointerMove(e, entityId, data, x, y, unitStr)}"
        @pointerleave="${(e: PointerEvent) => this._handlePointerLeave(e)}"
        @pointercancel="${(e: PointerEvent) => this._handlePointerLeave(e)}"
        @pointerup="${(e: PointerEvent) => this._handlePointerLeave(e)}"
      ></rect>
    `;
  }

  static get styles() {
    return [unsafeCSS(styles)];
  }
}

if (!customElements.get(ELEMENT_NAME)) {
  customElements.define(ELEMENT_NAME, SeaTemperaturesCard);
}

window.customCards = window.customCards || [];
if (!window.customCards.some((card) => card.type === ELEMENT_NAME)) {
  window.customCards.push({
    type: ELEMENT_NAME,
    name: 'Sea Temperatures Card',
    description: 'Display current and historical sea temperatures.',
    preview: true,
    documentationURL: 'https://github.com/timmaurice/sea-temperatures',
    getEntitySuggestion: (hass: HomeAssistant, entityId: string) => {
      const entity = hass.states[entityId];
      if (entityId.startsWith('sensor.seatemperatures_') && entity && isWaterTemperature(hass, entity)) {
        return {
          config: {
            type: `custom:${ELEMENT_NAME}`,
            places: [entityId],
          },
        };
      }
      return null;
    },
  });
}
