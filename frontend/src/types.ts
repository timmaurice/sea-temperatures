export interface LovelaceGridOptions {
  columns?: number | 'full';
  min_columns?: number;
  max_columns?: number;
  rows?: number | 'auto';
  min_rows?: number;
  max_rows?: number;
}

export interface HassDevice {
  id: string;
  name: string;
  integration?: string;
  name_by_user?: string;
}

export interface FrontendLocaleData {
  language: string;
  // 'language' and 'none' are part of Home Assistant's own enum: the first
  // follows the interface language, the second turns formatting off entirely.
  number_format: 'comma_decimal' | 'decimal_comma' | 'space_comma' | 'system' | 'language' | 'none';
  time_format: '12' | '24' | 'system' | 'am_pm' | 'language';
  // You can expand this with more properties if needed
}

// A basic representation of the Home Assistant object
export interface HomeAssistant {
  states: { [entity_id: string]: HassEntity };
  entities: { [entity_id: string]: HassEntityRegistryDisplayEntry };
  devices: { [deviceId: string]: HassDevice };
  localize: (key: string, ...args: unknown[]) => string;
  language: string;
  locale: FrontendLocaleData;
  callWS: <T>(message: { type: string; [key: string]: unknown }) => Promise<T>;
  themes?: {
    darkMode?: boolean;
    [key: string]: unknown;
  };
  // You can expand this with more properties from the hass object if needed
}

// A basic representation of a Home Assistant entity state object
export interface HassEntity {
  entity_id: string;
  state: string;
  attributes: {
    friendly_name?: string;
    unit_of_measurement?: string;
    [key: string]: unknown;
  };
  last_changed: string;
  last_updated: string;
}

export interface HassEntityRegistryDisplayEntry {
  entity_id: string;
  display_precision?: number;
  device_id?: string;
  domain?: string;
  platform?: string;
}

// A basic representation of a Lovelace card
export interface LovelaceCard extends HTMLElement {
  hass?: HomeAssistant;
  editMode?: boolean;
  setConfig(config: LovelaceCardConfig): void;
  getCardSize?(): number | Promise<number>;
}

// A basic representation of a Lovelace card configuration
export interface LovelaceCardConfig {
  type: string;
  [key: string]: unknown;
}

export interface LovelaceCardEditor extends HTMLElement {
  hass?: HomeAssistant;
  setConfig(config: LovelaceCardConfig): void;
}

export type PlaceConfig = string | { device: string; name?: string };

export interface SeaTemperaturesCardConfig extends LovelaceCardConfig {
  places: PlaceConfig[];
  title?: string;
  sort_by?: 'default' | 'name' | 'temp_asc' | 'temp_desc';
  show_last_updated?: boolean;
  show_trend?: boolean;
  show_stats?: boolean;
  show_chart?: boolean;
  show_country?: boolean;
  show_bathing?: boolean;
  chart_smoothing?: 'smooth' | 'linear' | 'step';
}
