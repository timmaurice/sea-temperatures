import { LitElement, TemplateResult, html, svg, unsafeCSS } from 'lit';
import { property, state, query } from 'lit/decorators.js';
import {
  HassEntity,
  HomeAssistant,
  LovelaceCard,
  LovelaceCardEditor,
  PlaceConfig,
  SeaTemperaturesCardConfig,
  LovelaceGridOptions,
} from './types.js';
import { localize } from './localize.js';
import { fireEvent } from './utils.js';
import { EntityProblem, renderEntityWarning, resolveEntity } from './entity-resolution.js';
import { formatDate, formatMonthDay, formatNumber, formatShortDateTime, isNumeric } from './format.js';
import { scaleTime, scaleLinear, type ScaleLinear, type ScaleTime } from 'd3-scale';
import { line, area, curveMonotoneX, curveLinear, curveStepAfter } from 'd3-shape';
import { extent, bisector } from 'd3-array';
import styles from './styles/card.styles.scss';

const ELEMENT_NAME = 'sea-temperatures-card';
const EDITOR_ELEMENT_NAME = `${ELEMENT_NAME}-editor`;

const MIN_GRID_ROWS = 2;

// Narrowest chart the card draws. Below it the chart scales down instead of
// forcing the card wider than its slot.
const CHART_MIN_WIDTH = 100;

// Heights of the card's parts, measured against a rendered card. They only have
// to be close: the grid rounds up to whole rows anyway.
const CARD_PADDING = 32; // .card-content, top and bottom
const CARD_HEADER_HEIGHT = 68; // ha-card's own title bar
const PLACE_HEADER_HEIGHT = 62; // name, timestamp and reading, plus its margin
const PLACE_STATS_HEIGHT = 57;
const PLACE_CHART_HEIGHT = 136; // 120px chart plus its margin
const PLACE_BATHING_HEIGHT = 59; // rating line, scale and its limits
const PLACE_WARNING_HEIGHT = 40;
const PLACE_ROW_SEPARATION = 28; // row padding plus the flex gap between rows

// Bathing levels by their lower limit in °C. Cold shock is likely below 15 °C, and
// breathing is affected up to about 25 °C (RNLI, National Center for Cold Water Safety).
const BATHING_SCALE_MAX = 32;
const BATHING_LEVELS = [
  { key: 'warm', from: 25 },
  { key: 'cool', from: 21 },
  { key: 'cold', from: 15 },
  { key: 'dangerous', from: -Infinity },
];

interface SeaTemperatureData {
  name: string;
  country?: string;
  temperature: string;
  yesterday?: string;
  last_week?: string;
  date?: string;
  average_min?: string;
  average_max?: string;
  average_avg?: string;
  unit?: string;
  entity_id: string;
  unavailable: boolean;
  /** Set when the configured target could not be resolved to a usable sensor. */
  problem?: EntityProblem;
}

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
    loadCardHelpers(): Promise<void>;
  }

  interface CustomCard {
    type: string;
    name: string;
    description: string;
    documentationURL: string;
    preview?: boolean;
    getEntitySuggestion?: (hass: HomeAssistant, entityId: string) => { config: Record<string, unknown> } | null;
  }
}

export class SeaTemperaturesCard extends LitElement implements LovelaceCard {
  @property({ attribute: false }) public hass!: HomeAssistant;
  @query('ha-card') private _card!: LovelaceCard;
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
    const place = candidates.find((entityId) => SeaTemperaturesCard._isSuitablePlace(hass, entityId));
    return { places: place ? [place] : [] };
  }

  /** A sensor that reports a number and carries this integration's own attributes. */
  private static _isSuitablePlace(hass: HomeAssistant | undefined, entityId: string): boolean {
    const resolved = resolveEntity(hass, entityId, { domain: 'sensor', numeric: true });
    if (!resolved.ok) return false;
    const attributes = resolved.entity.attributes;
    return attributes.yesterday !== undefined || attributes.charts !== undefined;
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
      if (config.show_stats !== false && this._hasStats(place)) height += PLACE_STATS_HEIGHT;
      if (config.show_chart !== false && this._hasChart(place)) height += PLACE_CHART_HEIGHT;
    }

    return height;
  }

  /** The stats grid collapses when a place has none of the three values. */
  private _hasStats(place?: SeaTemperatureData): boolean {
    if (!place) return true;
    return [place.yesterday, place.last_week, place.average_avg].some((value) => value !== undefined);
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

    const places = this._computePlacesData(hass, config);
    this._placesMemo = {
      states: hass.states,
      entities: hass.entities,
      devices: hass.devices,
      config,
      places,
    };
    return places;
  }

  /** A row that carries the reason a target could not be used instead of a reading. */
  private _problemPlace(target: string, customName: string | undefined, problem: EntityProblem): SeaTemperatureData {
    return {
      name: customName || target,
      temperature: '',
      entity_id: target,
      // Sorts with the unavailable places, at the end of the list.
      unavailable: true,
      problem,
    };
  }

  private _computePlacesData(hass: HomeAssistant, config: SeaTemperaturesCardConfig): SeaTemperatureData[] {
    const places: SeaTemperatureData[] = [];
    // Only a device-id place needs the full list, and this runs on every state change.
    let allEntities: HassEntity[] | undefined;

    config.places.forEach((place: PlaceConfig) => {
      const target = typeof place === 'string' ? place : place.device;
      const customName = typeof place === 'object' ? place.name : undefined;

      let tempEntity: HassEntity | undefined;
      let deviceId: string | undefined;

      if (target && target.includes('.')) {
        // Target is an entity_id. A place has to be a numeric sensor: anything
        // else used to be dropped without a word, or rendered as its raw state
        // with a degree sign glued on ("on°C").
        const resolved = resolveEntity(hass, target, { domain: 'sensor', numeric: true });
        if (!resolved.ok && resolved.reason !== 'unavailable') {
          places.push(this._problemPlace(target, customName, resolved.reason));
          return;
        }
        tempEntity = hass.states[target];
        deviceId = hass.entities[target]?.device_id;
      } else {
        // Target is likely a device_id
        deviceId = target;
        allEntities ??= Object.values(hass.states);
        const deviceEntities = allEntities.filter(
          (entity) => hass.entities[entity.entity_id]?.device_id === deviceId && entity.entity_id.startsWith('sensor.'),
        );

        if (deviceEntities.length === 0) {
          places.push(this._problemPlace(target, customName, 'not_found'));
          return;
        }

        // Find the main temperature sensor:
        // 1. Prioritize entity with 'yesterday' attribute (main sensor)
        // 2. Then by unit of measurement
        // 3. Fallback to first sensor
        tempEntity =
          deviceEntities.find((e) => e.attributes.yesterday !== undefined) ||
          deviceEntities.find(
            (e) => e.attributes.unit_of_measurement === '°C' || e.attributes.unit_of_measurement === '°F',
          ) ||
          deviceEntities[0];
      }

      if (tempEntity) {
        // The sensor picked off a device gets the same treatment.
        const resolved = resolveEntity(hass, tempEntity.entity_id, { domain: 'sensor', numeric: true });
        if (!resolved.ok && resolved.reason !== 'unavailable') {
          places.push(this._problemPlace(tempEntity.entity_id, customName, resolved.reason));
          return;
        }

        const attr = tempEntity.attributes;
        const isUnavailable = tempEntity.state === 'unavailable' || tempEntity.state === 'unknown';
        const device = deviceId ? hass.devices[deviceId] : undefined;
        const baseName = device?.name_by_user || device?.name || attr.friendly_name || 'Unknown';
        const isFahrenheit = attr.unit_of_measurement === '°F' || attr.unit_of_measurement === 'F';
        const convert = (val: unknown) => {
          if (val === undefined || val === null || isNaN(parseFloat(String(val)))) return undefined;
          const c = parseFloat(String(val));
          return isFahrenheit ? String(Math.round((c * 1.8 + 32) * 100) / 100) : String(c);
        };

        places.push({
          name: customName || baseName,
          country: config.show_country && attr.country ? String(attr.country) : undefined,
          temperature: tempEntity.state,
          yesterday: convert(attr.yesterday),
          last_week: convert(attr.last_week),
          date: attr.date ? String(attr.date) : undefined,
          average_min: convert(attr.average_min),
          average_max: convert(attr.average_max),
          average_avg: convert(attr.average_avg),
          unit: attr.unit_of_measurement || '°C',
          entity_id: tempEntity.entity_id,
          unavailable: isUnavailable,
        });
      }
    });

    if (config.sort_by) {
      places.sort((a, b) => {
        if (config.sort_by === 'name') {
          return a.name.localeCompare(b.name);
        }
        if (config.sort_by === 'temp_asc' || config.sort_by === 'temp_desc') {
          const tempA = parseFloat(a.temperature);
          const tempB = parseFloat(b.temperature);
          // Unavailable places sort last in both directions rather than reading as -Inf.
          const valA = isNaN(tempA) ? null : tempA;
          const valB = isNaN(tempB) ? null : tempB;
          if (valA === null || valB === null) {
            if (valA === valB) return 0;
            return valA === null ? 1 : -1;
          }

          if (config.sort_by === 'temp_asc') {
            return valA - valB;
          } else {
            return valB - valA;
          }
        }
        return 0; // 'default'
      });
    }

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
      const hasChanged = places.some((p) => oldHass.states[p.entity_id] !== this.hass.states[p.entity_id]);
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

      const isFahrenheit =
        entity?.attributes?.unit_of_measurement === '°F' || entity?.attributes?.unit_of_measurement === 'F';

      const points = labels
        .map((label, index) => {
          const date = this._parseChartLabel(label, now);
          if (!date) return undefined;

          let value = parseFloat(String(series[index]));
          if (isNaN(value)) return undefined;
          if (isFahrenheit) value = Math.round((value * 1.8 + 32) * 100) / 100;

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
    if (place.country) parts.push(place.country);
    parts.push(place.unavailable ? place.temperature : `${place.temperature}${place.unit ?? ''}`);
    return parts.join(', ');
  }

  /** Screen-reader summary for the 30-day chart, which is otherwise invisible to AT. */
  private _chartAriaLabel(place: SeaTemperatureData, data: HistoryPoint[]): string {
    const values = data.map((p) => p.value);
    const unit = place.unit ?? '';
    const format = (v: number) => `${formatNumber(v, this.hass)}${unit}`;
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

  private _renderTrend(yesterday: string | undefined, currentState: string, unit: string = ''): TemplateResult {
    if (!this._config.show_trend) return html``;
    const oldState = yesterday;
    if (oldState === undefined || isNaN(parseFloat(currentState)) || isNaN(parseFloat(oldState))) return html``;

    const currentVal = parseFloat(currentState);
    const oldVal = parseFloat(oldState);

    const delta = currentVal - oldVal;
    const roundedDelta = Math.round(delta * 10) / 10;

    if (Math.abs(roundedDelta) > 0) {
      const isPos = roundedDelta > 0;
      const deltaFormatted = formatNumber(Math.abs(roundedDelta), this.hass, {
        minimumFractionDigits: 1,
        maximumFractionDigits: 1,
      });
      const deltaClass = isPos ? 'pos' : 'neg';
      const deltaIcon = isPos ? '↑' : '↓';
      const deltaSign = isPos ? '+' : '-';
      return html`<div class="stat-delta ${deltaClass} current-trend">
        ${deltaIcon} ${deltaSign}${deltaFormatted}${unit}
      </div>`;
    }
    const zero = formatNumber(0, this.hass, { minimumFractionDigits: 1, maximumFractionDigits: 1 });
    return html`<div class="stat-delta neu current-trend">→ ${zero}${unit}</div>`;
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
                          ${place.country ? html`<span class="place-country">${place.country}</span>` : ''}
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
                            : html`<span class="temp-value"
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
                                ${this._renderTrend(place.yesterday, place.temperature, place.unit)}`
                        }
                      </div>
                    </div>

                    ${this._config.show_bathing ? this._renderBathing(place) : ''}
                    ${
                      this._config.show_stats !== false
                        ? html`
                            <div class="stats-grid">
                              ${this._renderStat(localize(this.hass, 'card.yesterday'), place.yesterday, place.unit)}
                              ${this._renderStat(localize(this.hass, 'card.last_week'), place.last_week, place.unit)}
                              ${this._renderStat(localize(this.hass, 'card.average_avg'), place.average_avg, place.unit)}
                            </div>
                          `
                        : ''
                    }
                    ${this._config.show_chart !== false ? this._renderChart(place) : ''}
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
    const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(place.date ?? '');
    if (match) {
      // Built from parts so a bare ISO date is not shifted by the time zone.
      return formatDate(new Date(Number(match[1]), Number(match[2]) - 1, Number(match[3])), this.hass);
    }
    const state = this.hass.states[place.entity_id];
    return state ? formatShortDateTime(new Date(state.last_updated), this.hass) : '';
  }

  /** Intl options for the precision the user chose for the entity in HA, if any. */
  private _precisionOptions(entityId: string): Intl.NumberFormatOptions | undefined {
    const precision = this.hass.entities?.[entityId]?.display_precision;
    if (typeof precision !== 'number' || precision < 0 || precision > 20) return undefined;
    return { minimumFractionDigits: precision, maximumFractionDigits: precision };
  }

  /** How the water feels for a swim, as a rating and a marker on a scale. */
  private _renderBathing(place: SeaTemperatureData): TemplateResult {
    if (!isNumeric(place.temperature)) return html``;

    const isFahrenheit = place.unit === '°F' || place.unit === 'F';
    const value = Number(place.temperature);
    const celsius = isFahrenheit ? (value - 32) / 1.8 : value;
    const level = BATHING_LEVELS.find(({ from }) => celsius >= from)!.key;
    const position = (degrees: number) =>
      `${(Math.min(Math.max(degrees / BATHING_SCALE_MAX, 0), 1) * 100).toFixed(1)}%`;
    const limits = BATHING_LEVELS.map(({ from }) => from).filter(Number.isFinite);

    return html`
      <div class="bathing">
        <div>
          <span class="bathing-level">${localize(this.hass, `card.bathing.${level}`)}</span>
          <span class="bathing-hint">${localize(this.hass, `card.bathing.${level}_hint`)}</span>
        </div>
        <div class="bathing-scale" aria-hidden="true">
          <div class="bathing-marker" style="left: ${position(celsius)}"></div>
          ${limits.map(
            (limit) =>
              html`<span class="bathing-limit" style="left: ${position(limit)}"
                >${Math.round(isFahrenheit ? limit * 1.8 + 32 : limit)}°</span
              >`,
          )}
        </div>
      </div>
    `;
  }

  private _renderStat(label: string, value?: string, unit?: string): TemplateResult {
    if (!value || value === 'unknown' || value === 'unavailable') return html``;
    const numVal = Number(value);
    const isNumericValue = !isNaN(numVal);
    const formattedVal = isNumericValue ? formatNumber(numVal, this.hass) : value;

    return html`
      <div class="stat-item">
        <span class="stat-label">${label}</span>
        <span class="stat-value">${formattedVal}${isNumericValue ? unit : ''}</span>
      </div>
    `;
  }

  private _renderChart(place: SeaTemperatureData): TemplateResult {
    const data = this._chartData[place.entity_id];

    if (!data || data.length < 2) {
      return html``;
    }

    return html`
      <div class="chart-container">
        <svg
          viewBox="0 0 ${this._chartWidth} 120"
          preserveAspectRatio="xMidYMid meet"
          id="chart-${place.entity_id.replace(/\./g, '-')}"
          role="img"
          aria-label=${this._chartAriaLabel(place, data)}
        >
          ${this._drawChart(place.entity_id, data, place)}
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

    const bg = hoverGroup.querySelector('.hover-tooltip-bg') as SVGRectElement;
    const textVal = hoverGroup.querySelector('.hover-tooltip-text') as SVGTextElement;
    const textDate = hoverGroup.querySelector('.hover-tooltip-date') as SVGTextElement;

    const width = this._chartWidth;
    const tooltipBgWidth = 70;

    // Bound the background rect within the SVG width
    const tooltipRectX = Math.max(0, Math.min(hx - tooltipBgWidth / 2, width - tooltipBgWidth));

    // The text should always be exactly in the center of the background rect
    const tooltipX = tooltipRectX + tooltipBgWidth / 2;
    const textAnchor = 'middle';

    const tooltipY = Math.max(0, hy - 34);
    const textLine1Y = tooltipY + 11;
    const textLine2Y = tooltipY + 23;

    bg.setAttribute('x', String(tooltipRectX));
    bg.setAttribute('y', String(tooltipY));

    textVal.setAttribute('x', String(tooltipX));
    textVal.setAttribute('y', String(textLine1Y));
    textVal.setAttribute('text-anchor', textAnchor);
    const formattedVal = formatNumber(closestPoint.value, this.hass);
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

  private _drawChart(entityId: string, data: HistoryPoint[], place: SeaTemperatureData): TemplateResult {
    const width = this._chartWidth;
    const height = 120;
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
    if (place.average_min) allValues.push(parseFloat(place.average_min));
    if (place.average_max) allValues.push(parseFloat(place.average_max));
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

    const areaGen = area<HistoryPoint>()
      .x((d) => x(d.date))
      .y0(height - margin.bottom)
      .y1((d) => y(d.value))
      .curve(curveType);

    const renderRefLine = (val?: string, className?: string, label?: string) => {
      if (!val) return null;
      const v = parseFloat(val);
      if (isNaN(v)) return null;
      const yPos = y(v);
      const unitStr = place.unit || '°C';
      const value = formatNumber(v, this.hass, { minimumFractionDigits: 1, maximumFractionDigits: 1 });
      const displayText = label ? (isNarrow ? `${value}${unitStr}` : `${label} ${value}${unitStr}`) : '';
      return svg`
        <line
          class="ref-line ${className}"
          x1="${margin.left}"
          x2="${width - margin.right}"
          y1="${yPos}"
          y2="${yPos}"
        ></line>
        ${displayText ? svg`<text class="ref-label ${className}" x="${width - margin.right + 4}" y="${yPos}" text-anchor="start">${displayText}</text>` : ''}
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
        fill="var(--primary-color, #0077be)"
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
        <linearGradient id="gradient-${entityId.replace(/\./g, '-')}" x1="0%" y1="100%" x2="0%" y2="0%">
          <stop offset="0%" style="stop-color: var(--primary-color, #0077be); stop-opacity: 0.1"></stop>
          <stop offset="100%" style="stop-color: var(--error-color, #db4437); stop-opacity: 0.4"></stop>
        </linearGradient>
      </defs>
      <text class="axis-label start" x="${margin.left}" y="${height - 5}">${formatDate(startDate)}</text>
      <text class="axis-label end" x="${width - margin.right}" y="${height - 5}" text-anchor="end">${formatDate(endDate)}</text>

      <path class="chart-area" d="${areaGen(data) || ''}" fill="url(#gradient-${entityId.replace(/\./g, '-')})"></path>
      <path
        class="chart-line"
        d="${lineGen(data) || ''}"
        fill="none"
        stroke="var(--primary-color, #0077be)"
        stroke-width="2"
      ></path>

      ${renderRefLine(place.average_min, 'min', localize(this.hass, 'card.min'))}
      ${renderRefLine(place.average_max, 'max', localize(this.hass, 'card.max'))}
      ${renderRefLine(place.average_avg, 'avg', localize(this.hass, 'card.avg'))}

      ${minPoint ? svg`<circle class="extrema-dot min" cx="${x(minPoint.date)}" cy="${y(minPoint.value)}" r="3"></circle>` : ''}
      ${maxPoint ? svg`<circle class="extrema-dot max" cx="${x(maxPoint.date)}" cy="${y(maxPoint.value)}" r="3"></circle>` : ''}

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
      if (entityId.startsWith('sensor.seatemperatures_') && hass.states[entityId]) {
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
