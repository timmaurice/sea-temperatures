import { scaleLinear } from 'd3-scale';
import { HassEntity, HomeAssistant, PlaceConfig, SeaTemperaturesCardConfig } from './types.js';
import { EntityProblem, resolveEntity } from './entity-resolution.js';
import { isNumeric } from './format.js';

// Bathing levels by their lower limit in °C. Cold shock is likely below 15 °C, and
// breathing is affected up to about 25 °C (RNLI, National Center for Cold Water Safety).
export const BATHING_LEVELS = [
  { key: 'warm', from: 25, color: '#ff9800' },
  { key: 'cool', from: 21, color: '#41bdf5' },
  { key: 'cold', from: 15, color: '#2f7df6' },
  { key: 'dangerous', from: -Infinity, color: '#1a3fb8' },
];
const [WARM, COOL, COLD, DANGEROUS] = BATHING_LEVELS;

/**
 * The colour of water by its temperature in °C, for every number and the chart: that of the bathing scale, but gradual
 * and red for hot water. Pale yellow lies between blue and orange, which would mix to a muddy green.
 */
export const waterColor = scaleLinear<string>()
  .domain([5, COLD.from, COOL.from, 23.5, 24.2, 25.5, 27, 29])
  .range([DANGEROUS.color, COLD.color, COOL.color, COOL.color, '#ffe082', '#ffb74d', WARM.color, '#db4437'])
  .clamp(true);

/** The colour of a place's reading, or undefined without one. */
export function placeColor(place: SeaTemperatureData): string | undefined {
  return isNumeric(place.temperature) ? waterColor(toCelsius(Number(place.temperature), place.unit)) : undefined;
}

export interface SeaReading {
  value: number;
  unit: string;
  /** In degrees: where waves come from, and where a current goes. */
  direction?: number;
  /** When it was like this: up to a day ago, depending on the interval the user chose. */
  time?: string;
}

export interface SeaTemperatureData {
  name: string;
  /** Without area and country, for the small card and the badge. */
  short_name: string;
  country?: string;
  /** The lake a place is at, unless its name says so. */
  lake?: string;
  temperature: string;
  yesterday?: string;
  last_week?: string;
  date?: string;
  /** Where the reading comes from. */
  source?: string;
  /** The source reports ice on the water. */
  ice?: boolean;
  /** The air and the sea at this moment, where a model covers it. */
  air?: SeaReading;
  waves?: SeaReading;
  current?: SeaReading;
  /** The entities of those three, also while they have no reading. */
  sea_entities?: string[];
  average_min?: string;
  average_max?: string;
  average_avg?: string;
  /** Mean of the last 30 days. */
  month_avg?: string;
  unit?: string;
  entity_id: string;
  unavailable: boolean;
  /** Set when the configured target could not be resolved to a usable sensor. */
  problem?: EntityProblem;
}

/** A temperature in the unit a sensor is set to. Rounded: 21 °C is 69.80000000000001 °F otherwise. */
export function fromCelsius(celsius: number, unit?: string): number {
  if (unit === '°F' || unit === 'F') return Math.round((celsius * 1.8 + 32) * 100) / 100;
  return unit === 'K' ? Math.round((celsius + 273.15) * 100) / 100 : celsius;
}

type SeaStateEntities = { air?: string; waves?: string; current?: string };
const SEA_STATE_KEYS = ['air', 'waves', 'current'];

/** The sensors for air, waves and current of each device. The registry only changes when an entity does. */
const seaStateOfRegistry = new WeakMap<object, Map<string, SeaStateEntities>>();

function seaStateEntities(hass: HomeAssistant, deviceId: string | undefined): SeaStateEntities {
  let devices = seaStateOfRegistry.get(hass.entities);
  if (!devices) {
    devices = new Map();
    for (const [id, { platform, device_id: device, translation_key: key }] of Object.entries(hass.entities)) {
      if (platform !== 'seatemperatures' || !device || !key || !SEA_STATE_KEYS.includes(key)) continue;
      devices.set(device, { ...devices.get(device), [key]: id });
    }
    seaStateOfRegistry.set(hass.entities, devices);
  }
  return (deviceId && devices.get(deviceId)) || {};
}

function seaReading(entity: HassEntity | undefined): SeaReading | undefined {
  if (!entity || !isNumeric(entity.state)) return undefined;
  const { unit_of_measurement: unit, direction, time } = entity.attributes;
  return {
    value: Number(entity.state),
    unit: unit ?? '',
    direction: isNumeric(direction) ? Number(direction) : undefined,
    time: time ? String(time) : undefined,
  };
}

/** The mean of the 30-day series in °C, or undefined for less than two days. */
function monthMean(charts: unknown): number | undefined {
  const series = (charts as { last_thirty?: { series?: unknown } } | undefined)?.last_thirty?.series;
  const values = Array.isArray(series) ? series.filter(isNumeric).map(Number) : [];
  return values.length < 2
    ? undefined
    : Math.round((values.reduce((sum, value) => sum + value, 0) / values.length) * 100) / 100;
}

/** The registry tells the air from the water: without a reading, their sensors look the same. */
const isAir = (hass: HomeAssistant, entityId: string) => {
  const entry = hass.entities?.[entityId];
  return entry?.platform === 'seatemperatures' && entry.translation_key === 'air';
};

/** The sensors a place cannot be picked from, though they report a temperature. */
export const airSensors = (hass: HomeAssistant | undefined): string[] =>
  Object.keys(hass?.entities ?? {}).filter((id) => isAir(hass!, id));

/** Tells the temperature of the water from the air, waves and current of a place. */
export function isWaterTemperature(hass: HomeAssistant, entity: HassEntity): boolean {
  if (isAir(hass, entity.entity_id)) return false;
  const { device_class: deviceClass, unit_of_measurement: unit } = entity.attributes;
  return deviceClass === 'temperature' || unit === '°C' || unit === '°F';
}

/** Without case, spaces and dots: "Lake St. Moritz" is Alplakes' "Lake St Moritz". */
const letters = (text: string) => text.toLowerCase().replace(/[^\p{L}]/gu, '');

/** A sensor that reports a number and carries this integration's own attributes. */
export function isSuitablePlace(hass: HomeAssistant | undefined, entityId: string): boolean {
  const resolved = resolveEntity(hass, entityId, { domain: 'sensor', numeric: true });
  if (!resolved.ok) return false;
  const attributes = resolved.entity.attributes;
  return attributes.yesterday !== undefined || attributes.charts !== undefined;
}

/** A row that carries the reason a target could not be used instead of a reading. */
function problemPlace(target: string, customName: string | undefined, problem: EntityProblem): SeaTemperatureData {
  return {
    name: customName || target,
    short_name: customName || target,
    temperature: '',
    entity_id: target,
    // Sorts with the unavailable places, at the end of the list.
    unavailable: true,
    problem,
  };
}

/** Reads the configured places from Home Assistant, in the configured order. */
export function computePlaces(
  hass: HomeAssistant,
  config: Pick<SeaTemperaturesCardConfig, 'places' | 'show_country' | 'sort_by'>,
): SeaTemperatureData[] {
  const places: SeaTemperatureData[] = [];
  // Only a device-id place needs the full list, and this runs on every state change.
  let allEntities: HassEntity[] | undefined;

  config.places.forEach((place: PlaceConfig) => {
    // An empty row in hand-written YAML is null; it then says that nothing was found.
    const target = typeof place === 'string' ? place : (place?.device ?? '');
    const customName = typeof place === 'object' ? place?.name : undefined;

    let tempEntity: HassEntity | undefined;
    let deviceId: string | undefined;

    if (target.includes('.')) {
      // Target is an entity_id. A place has to be a numeric sensor: anything
      // else used to be dropped without a word, or rendered as its raw state
      // with a degree sign glued on ("on°C").
      const resolved = resolveEntity(hass, target, { domain: 'sensor', numeric: true });
      if (!resolved.ok && resolved.reason !== 'unavailable') {
        places.push(problemPlace(target, customName, resolved.reason));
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
        places.push(problemPlace(target, customName, 'not_found'));
        return;
      }

      // Find the main temperature sensor:
      // 1. Prioritize entity with 'yesterday' attribute (main sensor)
      // 2. Then by device class or unit: without a reading it has no other attributes
      // 3. Fallback to first sensor
      tempEntity =
        deviceEntities.find((e) => e.attributes.yesterday !== undefined) ||
        deviceEntities.find((e) => isWaterTemperature(hass, e)) ||
        deviceEntities[0];
    }

    if (tempEntity) {
      // The sensor picked off a device gets the same treatment.
      const resolved = resolveEntity(hass, tempEntity.entity_id, { domain: 'sensor', numeric: true });
      if (!resolved.ok && resolved.reason !== 'unavailable') {
        places.push(problemPlace(tempEntity.entity_id, customName, resolved.reason));
        return;
      }
      // Air, waves or a current are numbers too, and would be rated as water.
      const { device_class: deviceClass } = tempEntity.attributes;
      if ((deviceClass && deviceClass !== 'temperature') || isAir(hass, tempEntity.entity_id)) {
        places.push(problemPlace(tempEntity.entity_id, customName, 'not_numeric'));
        return;
      }

      const attr = tempEntity.attributes;
      const isUnavailable = tempEntity.state === 'unavailable' || tempEntity.state === 'unknown';
      const device = deviceId ? hass.devices[deviceId] : undefined;
      const baseName = device?.name_by_user || device?.name || attr.friendly_name || 'Unknown';
      const name = customName || baseName;
      const convert = (val: unknown) => {
        if (val === undefined || val === null || isNaN(parseFloat(String(val)))) return undefined;
        return String(fromCelsius(parseFloat(String(val)), attr.unit_of_measurement));
      };

      const sea = seaStateEntities(hass, deviceId);

      places.push({
        name,
        short_name: customName || device?.name_by_user || String(attr.place || name),
        // The name of a new place ends in the country already.
        country:
          config.show_country && attr.country && !name.includes(String(attr.country))
            ? String(attr.country)
            : undefined,
        lake: attr.lake && !letters(name).includes(letters(String(attr.lake))) ? String(attr.lake) : undefined,
        temperature: tempEntity.state,
        yesterday: convert(attr.yesterday),
        last_week: convert(attr.last_week),
        date: attr.date ? String(attr.date) : undefined,
        source: attr.source ? String(attr.source) : undefined,
        ice: attr.ice === true,
        air: seaReading(hass.states[sea.air ?? '']),
        waves: seaReading(hass.states[sea.waves ?? '']),
        current: seaReading(hass.states[sea.current ?? '']),
        sea_entities: Object.values(sea),
        average_min: convert(attr.average_min),
        average_max: convert(attr.average_max),
        average_avg: convert(attr.average_avg),
        month_avg: convert(monthMean(attr.charts)),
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

export function toCelsius(value: number, unit?: string): number {
  // Rounded: 69.8 °F would come out as 20.999999999999996 and miss the limit at 21.
  if (unit === '°F' || unit === 'F') return Math.round((value - 32) / 0.018) / 100;
  return unit === 'K' ? Math.round((value - 273.15) * 100) / 100 : value;
}

/** How the water feels for a swim, or undefined without a reading. */
export function bathingLevel(place: SeaTemperatureData): (typeof BATHING_LEVELS)[number] | undefined {
  if (!isNumeric(place.temperature)) return undefined;
  const celsius = toCelsius(Number(place.temperature), place.unit);
  return BATHING_LEVELS.find(({ from }) => celsius >= from);
}

/**
 * The difference to yesterday or to the average, to a tenth of a degree, and the text key of what it is compared with.
 * Open-Meteo has no ten years of history, so its average is that of the last 30 days. For the other sources that history
 * is still loading: comparing with 30 days until then could show the opposite.
 */
export function trendOf(
  place: SeaTemperatureData,
  trend: SeaTemperaturesCardConfig['trend'] = 'yesterday',
): { delta: number; reference: string } | undefined {
  const [reference, value] =
    trend !== 'average'
      ? ['card.yesterday', place.yesterday]
      : place.average_avg !== undefined
        ? ['card.average_avg', place.average_avg]
        : ['card.month_avg', place.source === 'NOAA' || place.source === 'Alplakes' ? undefined : place.month_avg];
  const delta = parseFloat(place.temperature) - parseFloat(value ?? '');
  return isNaN(delta) ? undefined : { delta: Math.round(delta * 10) / 10, reference };
}

/**
 * Red for warmer and blue for colder, the stronger the larger the difference; no colour without one.
 * From one day to the next, a degree is as much as three are against the average.
 */
export function trendColor(delta: number, trend: SeaTemperaturesCardConfig['trend'] = 'yesterday'): string | undefined {
  if (!delta) return undefined;
  const share = Math.min(1, Math.abs(delta) / (trend === 'average' ? 3 : 1));
  const color = delta > 0 ? 'var(--error-color, #db4437)' : 'var(--info-color, #039be5)';
  return `color-mix(in srgb, ${color} ${Math.round(40 + 60 * share)}%, var(--secondary-text-color))`;
}
