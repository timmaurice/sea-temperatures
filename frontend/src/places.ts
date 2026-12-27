import { HassEntity, HomeAssistant, PlaceConfig, SeaTemperaturesCardConfig } from './types.js';
import { EntityProblem, resolveEntity } from './entity-resolution.js';
import { isNumeric } from './format.js';

// Bathing levels by their lower limit in °C. Cold shock is likely below 15 °C, and
// breathing is affected up to about 25 °C (RNLI, National Center for Cold Water Safety).
// The colours are those of the scale in card.styles.scss.
export const BATHING_LEVELS = [
  { key: 'warm', from: 25, color: '#ff9800' },
  { key: 'cool', from: 21, color: '#41bdf5' },
  { key: 'cold', from: 15, color: '#2f7df6' },
  { key: 'dangerous', from: -Infinity, color: '#1a3fb8' },
];

export interface SeaTemperatureData {
  name: string;
  /** Without area and country, for the small card and the badge. */
  short_name: string;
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

/** A temperature in the unit a sensor is set to. Rounded: 21 °C is 69.80000000000001 °F otherwise. */
export function fromCelsius(celsius: number, unit?: string): number {
  if (unit === '°F' || unit === 'F') return Math.round((celsius * 1.8 + 32) * 100) / 100;
  return unit === 'K' ? Math.round((celsius + 273.15) * 100) / 100 : celsius;
}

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
        places.push(problemPlace(tempEntity.entity_id, customName, resolved.reason));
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

      places.push({
        name,
        short_name: customName || device?.name_by_user || String(attr.place || name),
        // The name of a new place ends in the country already.
        country:
          config.show_country && attr.country && !name.includes(String(attr.country))
            ? String(attr.country)
            : undefined,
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

export function toCelsius(place: SeaTemperatureData): number {
  const value = Number(place.temperature);
  // Rounded: 69.8 °F would come out as 20.999999999999996 and miss the limit at 21.
  if (place.unit === '°F' || place.unit === 'F') return Math.round((value - 32) / 0.018) / 100;
  return place.unit === 'K' ? Math.round((value - 273.15) * 100) / 100 : value;
}

/** How the water feels for a swim, or undefined without a reading. */
export function bathingLevel(place: SeaTemperatureData): (typeof BATHING_LEVELS)[number] | undefined {
  if (!isNumeric(place.temperature)) return undefined;
  const celsius = toCelsius(place);
  return BATHING_LEVELS.find(({ from }) => celsius >= from);
}

/** The change since yesterday to a tenth of a degree, or undefined when either reading is missing. */
export function trendDelta(current: string, yesterday: string | undefined): number | undefined {
  const delta = parseFloat(current) - parseFloat(yesterday ?? '');
  return isNaN(delta) ? undefined : Math.round(delta * 10) / 10;
}
