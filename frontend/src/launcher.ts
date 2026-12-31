import { LitElement, PropertyValues, TemplateResult, html, nothing, unsafeCSS } from 'lit';
import { property, state } from 'lit/decorators.js';
import {
  HomeAssistant,
  LovelaceCard,
  LovelaceCardEditor,
  LovelaceGridOptions,
  PlaceConfig,
  SeaTemperaturesCardConfig,
} from './types.js';
import { DEFAULTS, TREND, choice, withoutDefaults } from './editor.js';
import { formatDate, formatNumber, isNumeric, parseDay } from './format.js';
import { localize } from './localize.js';
import {
  SeaTemperatureData,
  bathingLevel,
  computePlaces,
  isSuitablePlace,
  isWaterTemperature,
  airSensors,
  placeColor,
  trendColor,
  trendOf,
} from './places.js';
import { fireEvent } from './utils.js';
import styles from './styles/launcher.styles.scss';

const CARD_ELEMENT_NAME = 'sea-temperatures-card';
const TILE_ELEMENT_NAME = 'sea-temperatures-tile-card';
const BADGE_ELEMENT_NAME = 'sea-temperatures-badge';
/** From this age in days on, a reading comes with its date. NOAA's are two days old, and stay while it is down. */
const OLD_READING = 7;
const DOCS = 'https://github.com/timmaurice/sea-temperatures';

export interface LauncherConfig {
  type: string;
  /** Badge: entity_id or device_id of a place. */
  place?: string;
  /** Small card: the places in the order of its rows; unset or empty is every place. */
  places?: PlaceConfig[];
  /** Badge: own name instead of the place's. */
  name?: string;
  /** Badge: false leaves the name out. */
  show_name?: boolean;
  /** Options for the card in the dialog. */
  card?: Partial<SeaTemperaturesCardConfig>;
}

declare global {
  interface Window {
    customBadges?: { type: string; name: string; description: string; documentationURL?: string; preview?: boolean }[];
  }
}

/** Every place of this integration, by name; a place at the sea has sensors for waves and current as well. */
function allPlaces(hass: HomeAssistant | undefined): string[] {
  return Object.keys(hass?.states ?? {})
    .filter((id) => id.startsWith('sensor.') && hass?.entities?.[id]?.platform === 'seatemperatures')
    .filter((id) => isWaterTemperature(hass!, hass!.states[id]))
    .sort();
}

/** Places in short; a tap opens the full card in a dialog over the dashboard. */
abstract class SeaTemperaturesLauncher extends LitElement {
  @property({ attribute: false }) public hass?: HomeAssistant;
  @state() protected _config?: LauncherConfig;
  /** The card in the dialog, while that is open. */
  @state() private _card?: LovelaceCard;
  /** The place in it, for screen readers. */
  private _cardName = '';
  /** The press began on the card, so its release elsewhere is a drag and not a tap beside it. */
  private _pressedCard = false;

  static styles = unsafeCSS(styles);

  protected abstract _places(): PlaceConfig[];
  protected abstract _renderContent(): TemplateResult;

  /** Never throws for a missing place: the picker preview must not turn into an error card. */
  public setConfig(config: LauncherConfig): void {
    if (!config || typeof config !== 'object') throw new Error('Invalid configuration');
    this._config = config;
  }

  protected shouldUpdate(changed: PropertyValues): boolean {
    const old = changed.get('hass') as HomeAssistant | undefined;
    const { hass } = this;
    if (this._card || changed.size > 1 || !old || !hass) return true;
    return (
      old.language !== hass.language ||
      old.locale !== hass.locale ||
      old.entities !== hass.entities ||
      old.devices !== hass.devices ||
      (old.states !== hass.states &&
        this._read(this._places()).some(({ entity_id: id }) => old.states[id] !== hass.states[id]))
    );
  }

  protected willUpdate(): void {
    if (this._card) this._card.hass = this.hass;
  }

  protected render(): TemplateResult | typeof nothing {
    if (!this.hass || !this._config) return nothing;
    return html`${this._renderContent()}${this._card ? this._renderDialog() : nothing}`;
  }

  protected _read(places: PlaceConfig[]): SeaTemperatureData[] {
    return computePlaces(this.hass!, { places });
  }

  /** Why a place cannot be shown: short enough for a row or badge, in full in the tooltip. */
  protected _renderHint(place: SeaTemperatureData): TemplateResult {
    const full = localize(this.hass, `card.entity_problem.${place.problem}`, { entity: place.entity_id });
    const short = localize(this.hass, place.problem === 'not_found' ? 'launcher.not_found' : 'launcher.no_data');
    return html`<span class="hint-text" title=${full} aria-label=${full} role="note">${short}</span>`;
  }

  /**
   * How the water feels and the change since yesterday or from the average, or that there is no reading.
   * An old reading has its date instead of the change.
   */
  private _facts(place: SeaTemperatureData): { text: string; color?: string }[] {
    const level = bathingLevel(place);
    if (!level) return [{ text: localize(this.hass, 'launcher.no_data') }];
    const trend = this._config?.card?.trend;
    const day = parseDay(place.date);
    const isOld = day !== undefined && Date.now() - day.getTime() >= OLD_READING * 86_400_000;
    const delta = isOld ? undefined : trendOf(place, trend)?.delta;
    const arrow = delta ? (delta > 0 ? '↑' : '↓') : '→';
    // What matters most comes first: what does not fit into a narrow row is left out.
    return [
      ...(place.ice ? [{ text: localize(this.hass, 'card.ice') }] : []),
      ...(isOld ? [{ text: formatDate(day, this.hass) }] : []),
      { text: localize(this.hass, `card.bathing.${level.key}`) },
      ...(delta === undefined
        ? []
        : [{ text: `${arrow} ${this._degrees(Math.abs(delta))}${place.unit}`, color: trendColor(delta, trend) }]),
    ];
  }

  private _degrees(value: number): string {
    return formatNumber(value, this.hass, { minimumFractionDigits: 1, maximumFractionDigits: 1 });
  }

  /** A place as a button: the reading on a disc in the colour of the water, the name and the facts. */
  protected _renderPlace(
    config: PlaceConfig,
    place: SeaTemperatureData,
    { kind, showName = true }: { kind: string; showName?: boolean },
  ): TemplateResult {
    const facts = this._facts(place);
    const hasReading = isNumeric(place.temperature);
    const value = Number(place.temperature);
    const reading = hasReading ? [`${this._degrees(value)}${place.unit}`] : [];
    const label = `${place.name}: ${[...reading, ...facts.map(({ text }) => text)].join(', ')}`;
    const color = placeColor(place);
    return html`<button
      class=${kind}
      style=${color ? `--water-color: ${color}` : nothing}
      title=${label}
      aria-label=${label}
      aria-haspopup="dialog"
      @click=${() => this._open(config, place.name)}
    >
      <span class="reading"
        >${hasReading ? html`<span class="value">${this._degrees(value)}°</span>` : html`<ha-icon icon="mdi:waves"></ha-icon>`}${place.ice ? html`<ha-icon class="ice" icon="mdi:snowflake"></ha-icon>` : nothing}</span
      >
      <span class="info"
        >${showName ? html`<span class="name">${place.short_name}</span>` : nothing}<span class="facts"
          >${facts.map(({ text, color }) => html`<span class="fact"><span style=${color ? `color: ${color}` : nothing}>${text}</span></span>`)}</span
        ></span
      >
    </button>`;
  }

  private _open(place: PlaceConfig, name: string): void {
    this._cardName = name;
    this._pressedCard = false;
    const card = document.createElement(CARD_ELEMENT_NAME) as LovelaceCard;
    card.setConfig({ ...this._config!.card, type: `custom:${CARD_ELEMENT_NAME}`, places: [place] });
    this._card = card;
  }

  private _close = (): void => {
    const dialog = this.shadowRoot?.querySelector('dialog');
    if (dialog?.open && typeof dialog.close === 'function') dialog.close();
    this._card = undefined;
  };

  private _renderDialog(): TemplateResult {
    // Home Assistant's more-info would open under this modal, so it closes before the event gets there.
    return html`<dialog
      aria-label=${this._cardName}
      @close=${this._close}
      @hass-more-info=${this._close}
      @pointerdown=${(ev: Event) => (this._pressedCard = ev.composedPath().includes(this._card!))}
      @click=${(ev: Event) => !this._pressedCard && !ev.composedPath().includes(this._card!) && this._close()}
    >
      <div class="bar">
        <button
          class="close"
          @click=${this._close}
          title=${localize(this.hass, 'launcher.close')}
          aria-label=${localize(this.hass, 'launcher.close')}
        >
          <ha-icon icon="mdi:close"></ha-icon>
        </button>
      </div>
      ${this._card}
    </dialog>`;
  }

  protected updated(): void {
    const dialog = this.shadowRoot?.querySelector('dialog');
    if (!dialog || dialog.open) return;
    // A modal in the top layer escapes the dashboard's stacking and overflow.
    if (typeof dialog.showModal === 'function') dialog.showModal();
    else dialog.setAttribute('open', '');
  }

  // Leaving the view drops the dialog from the top layer but keeps it open: coming back would show it inline.
  public disconnectedCallback(): void {
    super.disconnectedCallback();
    this._close();
  }
}

/** Places as rows in the size of Home Assistant's tile card. */
export class SeaTemperaturesTileCard extends SeaTemperaturesLauncher implements LovelaceCard {
  public static getStubConfig(): Record<string, unknown> {
    return {};
  }

  public static async getConfigElement(): Promise<LovelaceCardEditor> {
    return document.createElement(`${TILE_ELEMENT_NAME}-editor`) as LovelaceCardEditor;
  }

  protected _places(): PlaceConfig[] {
    const picked = this._config?.places;
    return Array.isArray(picked) && picked.length ? picked : allPlaces(this.hass);
  }

  public getCardSize(): number {
    return Math.max(this._places().length, 1);
  }

  public getGridOptions(): LovelaceGridOptions {
    return { columns: 12, min_columns: 3, rows: 'auto', min_rows: 1 };
  }

  protected _renderContent(): TemplateResult {
    const places = this._places();
    return html`<ha-card>
      ${this._read(places).map((place, index) =>
        place.problem
          ? html`<div class="row hint">${this._renderHint(place)}</div>`
          : this._renderPlace(places[index], place, { kind: 'row' }),
      )}
      ${places.length ? nothing : html`<div class="row hint">${localize(this.hass, 'launcher.empty')}</div>`}
    </ha-card>`;
  }
}

/** One place in a view's badge row. */
export class SeaTemperaturesBadge extends SeaTemperaturesLauncher {
  public static async getConfigElement(): Promise<LovelaceCardEditor> {
    return document.createElement(`${BADGE_ELEMENT_NAME}-editor`) as LovelaceCardEditor;
  }

  public static getStubConfig(hass?: HomeAssistant, entities?: string[]): Record<string, unknown> {
    const place = [...(entities ?? []), ...allPlaces(hass)].find((id) => isSuitablePlace(hass, id));
    return place ? { place } : {};
  }

  protected _places(): PlaceConfig[] {
    const { place, name } = this._config ?? {};
    if (!place) return [];
    return [name ? { device: place, name } : place];
  }

  protected _renderContent(): TemplateResult {
    const [config] = this._places();
    const place = config && this._read([config])[0];
    if (!place || place.problem) {
      const hint = place ? this._renderHint(place) : localize(this.hass, 'launcher.select');
      return html`<div class="badge"><ha-icon icon="mdi:alert-circle-outline"></ha-icon>${hint}</div>`;
    }
    return this._renderPlace(config, place, {
      kind: 'badge',
      showName: this._config!.show_name !== false,
    });
  }
}

const CARD_TOGGLES = Object.keys(DEFAULTS).filter((key) => key.startsWith('show_'));
const isEntity = (place: unknown): boolean => typeof place === 'string' && place.includes('.');

/** The place (badge) or places, and what the card in the dialog shows. */
abstract class SeaTemperaturesLauncherEditor extends LitElement implements LovelaceCardEditor {
  @property({ attribute: false }) public hass?: HomeAssistant;
  @state() private _config?: LauncherConfig;

  protected abstract readonly _badge: boolean;

  public setConfig(config: LauncherConfig): void {
    // A single place instead of a list shows every place, as an empty list does.
    const { places, ...rest } = config;
    this._config = Array.isArray(places) ? config : rest;
  }

  public schema(): Record<string, unknown>[] {
    const filter = [{ integration: 'seatemperatures' }];
    const entityFilter = [{ integration: 'seatemperatures', device_class: 'temperature' }];
    const { place, places } = this._config ?? {};
    const own = this._badge
      ? [
          {
            name: 'place',
            selector:
              !place || isEntity(place)
                ? { entity: { filter: entityFilter, exclude_entities: airSensors(this.hass) } }
                : { device: { filter } },
          },
          { name: 'name', selector: { text: {} } },
          { name: 'show_name', selector: { boolean: {} } },
        ]
      : // The picker only knows entities; devices and own names stay as written in YAML.
        (places ?? []).every(isEntity)
        ? [
            {
              name: 'places',
              selector: {
                entity: {
                  multiple: true,
                  reorder: true,
                  filter: entityFilter,
                  exclude_entities: airSensors(this.hass),
                },
              },
            },
          ]
        : [];
    return [
      ...own,
      {
        type: 'expandable',
        name: 'card',
        title: localize(this.hass, 'launcher.editor.card'),
        icon: 'mdi:arrow-expand-all',
        schema: [choice(this.hass, ...TREND), ...CARD_TOGGLES.map((name) => ({ name, selector: { boolean: {} } }))],
      },
    ];
  }

  private _computeLabel = ({ name }: { name: string }): string =>
    localize(
      this.hass,
      `${['place', 'name', 'show_name', 'card'].includes(name) ? 'launcher.editor' : 'editor'}.${name}`,
    );

  private _valueChanged(ev: CustomEvent<{ value: Partial<LauncherConfig> }>): void {
    ev.stopPropagation();
    if (!this._config) return;
    const config = { ...this._config, ...ev.detail.value };
    if (!config.place) delete config.place;
    if (!config.places?.length) delete config.places;
    if (!config.name) delete config.name;
    if (config.show_name !== false) delete config.show_name;
    const card = withoutDefaults({ ...config.card } as SeaTemperaturesCardConfig);
    if (Object.keys(card).length) config.card = card;
    else delete config.card;
    this._config = config;
    fireEvent(this, 'config-changed', { config });
  }

  protected render(): TemplateResult | typeof nothing {
    if (!this.hass || !this._config) return nothing;
    const data = {
      ...(this._badge ? { show_name: true } : {}),
      ...this._config,
      card: { ...DEFAULTS, ...this._config.card },
    };
    return html`<ha-form
      .hass=${this.hass}
      .data=${data}
      .schema=${this.schema()}
      .computeLabel=${this._computeLabel}
      @value-changed=${this._valueChanged}
    ></ha-form>`;
  }
}

export class SeaTemperaturesTileCardEditor extends SeaTemperaturesLauncherEditor {
  protected readonly _badge = false;
}

export class SeaTemperaturesBadgeEditor extends SeaTemperaturesLauncherEditor {
  protected readonly _badge = true;
}

for (const [tag, element] of [
  [TILE_ELEMENT_NAME, SeaTemperaturesTileCard],
  [BADGE_ELEMENT_NAME, SeaTemperaturesBadge],
  [`${TILE_ELEMENT_NAME}-editor`, SeaTemperaturesTileCardEditor],
  [`${BADGE_ELEMENT_NAME}-editor`, SeaTemperaturesBadgeEditor],
] as [string, CustomElementConstructor][]) {
  if (!customElements.get(tag)) customElements.define(tag, element);
}

window.customCards = window.customCards || [];
if (!window.customCards.some((card) => card.type === TILE_ELEMENT_NAME)) {
  window.customCards.push({
    type: TILE_ELEMENT_NAME,
    name: 'Sea Temperatures Tile',
    description: 'Sea temperatures, one short row per place; a tap opens the full card.',
    documentationURL: DOCS,
    preview: true,
  });
}
window.customBadges = window.customBadges || [];
if (!window.customBadges.some((badge) => badge.type === BADGE_ELEMENT_NAME)) {
  window.customBadges.push({
    type: BADGE_ELEMENT_NAME,
    name: 'Sea Temperatures Badge',
    description: 'The sea temperature of one place; a tap opens the full card.',
    documentationURL: DOCS,
    preview: true,
  });
}
