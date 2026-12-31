# Sea Temperatures Integration for Home Assistant

[![Marketplace / HACS](https://img.shields.io/badge/Marketplace%20%2F%20HACS-Default-41BDF5.svg?style=flat-square)](https://hacs.xyz/docs/marketplace/)
![GitHub release (latest by date)](https://img.shields.io/github/v/release/timmaurice/sea-temperatures?style=flat-square)
[![GH-downloads](https://img.shields.io/github/downloads/timmaurice/sea-temperatures/total?style=flat-square)](https://github.com/timmaurice/sea-temperatures/releases)
[![GH-last-commit](https://img.shields.io/github/last-commit/timmaurice/sea-temperatures.svg?style=flat-square)](https://github.com/timmaurice/sea-temperatures/commits/master)
[![GH-code-size](https://img.shields.io/github/languages/code-size/timmaurice/sea-temperatures.svg?style=flat-square)](https://github.com/timmaurice/sea-temperatures)
![GitHub](https://img.shields.io/github/license/timmaurice/sea-temperatures?style=flat-square)

This custom integration for Home Assistant shows the sea temperature at any coast in the world, using the daily satellite and buoy readings of [NOAA](https://www.ncei.noaa.gov/products/optimum-interpolation-sst), the US ocean agency. **It comes fully bundled with a beautiful custom Lovelace card!**

<picture><source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/timmaurice/sea-temperatures/main/docs/screenshots/card-dark.png"><img src="https://raw.githubusercontent.com/timmaurice/sea-temperatures/main/docs/screenshots/card-light.png" alt="The card with two beaches, each with its temperature, statistics and 30-day chart" width="500"></picture>

> Today's sea temperature, the 10-year average, and a 30-day trend for any point on or near the sea.

## Features

- **Global Coverage**: Search for any beach, town or island near the sea, any large lake, and most lakes in the Alps.
- **Detailed Attributes**: Provides today's temperature alongside yesterday, last week, 10-year averages, and a 30-day chart.
- **Device per Place**: Creates a dedicated device in Home Assistant for each monitored location.
- **Bundled Custom Card**: Displays current temperatures, a trend indicator (↑/↓/→) against the `yesterday` value, and a 30-day D3 historical area chart.
- **Badge and Small Card**: One line per place for dashboards with little room; a tap opens the full card in a dialog.
- **Touch Friendly**: The chart is scrubbable by touch and pen as well as by mouse, without blocking page scrolling.
- **Accessible**: Place rows are focusable and keyboard-operable, and both the row and the chart expose screen-reader summaries.
- **Bathing Scale** (optional): Rates how the water feels for a swim. It only looks at the temperature, not at waves, currents or water quality.
- **Graceful When Offline**: An unavailable or unknown place shows a dash instead of a bogus reading and sorts last.
- **Localization**: Supports English, German, Spanish, French, and Italian out of the box.

## Installation

<!-- ha-marketplace:exclude-start -->

### Marketplace or HACS (Recommended)

This integration is in the default catalog. From Home Assistant 2026.11, find it under **Settings** → **Marketplace**; on earlier versions, in the [Home Assistant Community Store (HACS)](https://hacs.xyz/). The button opens it in whichever of the two your Home Assistant has: _Note: Because the frontend card is bundled, you do not need to install a separate frontend repository!_

**Requires Home Assistant 2026.9.3 or newer** (declared in `hacs.json`). On an older core HACS lists the integration but refuses to install it.

<a href="https://my.home-assistant.io/redirect/hacs_repository/?owner=timmaurice&repository=sea-temperatures&category=integration" target="_blank" rel="noreferrer noopener"><img src="https://my.home-assistant.io/badges/hacs_repository.svg" alt="Open this repository in the Marketplace or HACS of your Home Assistant instance." /></a>

<!-- ha-marketplace:exclude-end -->

After installing from HACS, restart Home Assistant. The Marketplace sets up a new integration without a restart.

<!-- ha-marketplace:exclude-start -->

<details>
<summary>Manual Installation</summary>

1.  Using the tool of your choice, copy the `seatemperatures` folder from `custom_components` in this repository into your Home Assistant's `custom_components` directory.
2.  Restart Home Assistant.

</details>

<!-- ha-marketplace:exclude-end -->

## Configuration

### 1. Adding the Integration

Configuration is done entirely through the Home Assistant UI.

1.  Go to **Settings** -> **Devices & Services**.
2.  Click **Add Integration** and search for "Sea Temperature".
3.  Search for a beach, town or island, for example "Barcelona, Spain", and click **Submit**. The search text is sent to [OpenStreetMap](https://www.openstreetmap.org/copyright).
4.  Pick the place from the results and click **Submit**.

The readings come from a grid with cells about 28 km wide. The integration uses
the nearest cell with a sea temperature, up to about 100 km away, so the water
right at the beach can be warmer or colder. NOAA publishes one reading a day,
about two days later; the `date` attribute tells which day it is for.

NOAA's server cannot be reached from every network. If it does not answer, the
sea temperature comes from [Open-Meteo](https://open-meteo.com) (CC BY 4.0)
instead: calculated, for today, and without the 10-year average. It can differ by
a few degrees near river mouths. Where Open-Meteo has no temperature, as in parts
of the Great Lakes, the last reading from NOAA stays; its `date` tells how old it
is. The integration returns to NOAA by itself.

Without a 10-year average, the card shows the low, high and average of the last
30 days instead.

**Lakes** mostly use two other sources, whose values are calculated, not measured:

- Lakes in and around the Alps: [Alplakes](https://www.alplakes.eawag.ch) by Eawag (CC BY 4.0), about 125 lakes. One value for the whole lake at 1 m depth, so the water at the shore can be several degrees warmer in spring.
- Other large lakes: the DWD ICON weather model by [Open-Meteo](https://open-meteo.com) (CC BY 4.0), without a 10-year average. Values can be a few degrees off. Many lakes are missing from the model, and lakes above 2,000 m are left out because it is too inaccurate there.

The largest lakes, such as the Great Lakes, have values from NOAA. The 10-year average is loaded in the background and can take some minutes to appear, longer with many places.

In the search results, lakes are marked with 💧. If the nearest sea is more than
25 km from the place, you are asked first, as it may be at a lake or river that
has no temperature of its own.

Places added before version 4.0 keep their sensor and history. They are moved to
the nearest water automatically. A place that can't be moved shows an error:
remove it and add it again under the same name.

### 2. Changing the Update Interval

The integration polls every **2 hours** by default - NOAA publishes one
reading a day, so there is little to gain from polling harder. To change it, go
to **Settings** -> **Devices & Services** -> **Sea Temperatures** -> **Configure**
and set the interval (1-24 hours). The entry reloads itself; nothing is deleted,
so the recorded history is kept.

If the first fetch fails, Home Assistant tries again by itself. When the site
could not be reached at all, that happens within seconds at first and every 10
minutes at most. When the site answered with an error or without a reading, the
next try comes after an hour (Home Assistant 2026.11 or newer), so a site in
trouble is left alone. To try at once, reload the entry from its menu.

Repointing an existing entry at a _different_ place is deliberately not offered:
one entity holding two locations' readings would corrupt its long-term
statistics. Add a second entry instead.

If something goes wrong, the integration's overflow menu offers
**Download diagnostics** - it reports the entry, the coordinator state and a
summary of the 30-day series.

### 3. Adding the Dashboard Card

Once your sensor is set up, you can add the custom card to your Lovelace dashboard:

1. Edit your dashboard and click **Add Card**.
2. Search for "Custom: Sea Temperatures Card" or use the Manual YAML editor.

<details>
<summary>Dashboards in YAML mode</summary>

The integration registers the card as a Lovelace resource by itself only while
Lovelace is in **storage** mode. With `lovelace: mode: yaml` it logs a warning
and registers nothing, because the resource list is your file to own. Add it
yourself:

```yaml
lovelace:
  mode: yaml
  resources:
    - url: /seatemperatures_frontend/sea-temperatures-card.js?v=4.2.0
      type: module
```

**Raise the `?v=` on every update.** Home Assistant serves the bundled card with
`Cache-Control: max-age=2678400` - 31 days - so a browser that has the file
keeps the old one for a month unless the URL changes. In storage mode the
integration does this for you by appending the integration's version; in YAML
mode the query string is yours to bump.

</details>

**YAML Configuration:**

| Name                | Type    | Default      | Description                                                                                                                                                 |
| ------------------- | ------- | ------------ | ----------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `type`              | string  | **Required** | `custom:sea-temperatures-card`                                                                                                                              |
| `title`             | string  | `(none)`     | The title of the card.                                                                                                                                      |
| `places`            | list    | **Required** | A list of places to display. Can be entity IDs, device IDs, or objects with `device` and `name` (`name` is YAML only).                                      |
| `sort_by`           | string  | `default`    | Sort places by `default`, `name`, `temp_asc`, or `temp_desc`.                                                                                               |
| `show_last_updated` | boolean | `true`       | Show the last updated timestamp.                                                                                                                            |
| `show_trend`        | boolean | `true`       | Show how much warmer or colder the water is.                                                                                                                |
| `trend`             | string  | `yesterday`  | What the trend compares with: `yesterday`, or `average` for this day in the last 10 years. Without that history, `average` is the mean of the last 30 days. |
| `show_stats`        | boolean | `true`       | Show statistics (yesterday, last week, 10-year average).                                                                                                    |
| `show_chart`        | boolean | `true`       | Show historical 30-day D3 chart.                                                                                                                            |
| `show_country`      | boolean | `false`      | Append the country to the place name (e.g., Bondi Beach (Australia)).                                                                                       |
| `show_bathing`      | boolean | `false`      | Show how the water feels for a swim, from dangerously cold to warm (limits at 15, 21 and 25 °C).                                                            |
| `show_sea_state`    | boolean | `true`       | Show the air temperature and, by the sea, the waves and the current, as they are now. The arrows point the way the water moves.                             |
| `chart_smoothing`   | string  | `smooth`     | Algorithm for D3 chart drawing. Valid options: `smooth`, `linear`, `step`                                                                                   |

**YAML Example:**

```yaml
type: custom:sea-temperatures-card
title: My Favorite Beaches
places:
  - sensor.seatemperatures_barcelona_today
  - device: 5b1a09b17436b7a9e0f3e8f9d0c1b2a3
    name: My Local Beach
sort_by: name
show_country: true
```

Every card says so when there is ice on the water.

### Bathing Scale

With `show_bathing: true`, the card rates how the water feels for a swim. The temperature and the chart have the colour of the water, from dark blue to red, also without the scale.

<picture><source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/timmaurice/sea-temperatures/main/docs/screenshots/card-bathing-dark.png"><img src="https://raw.githubusercontent.com/timmaurice/sea-temperatures/main/docs/screenshots/card-bathing-light.png" alt="The card with a bathing scale for five places, from warm to a lake with ice" width="430"></picture>

### Badge and Small Card

For a dashboard with little room: `custom:sea-temperatures-badge` shows one place in the badge row at the top of a view, `custom:sea-temperatures-tile-card` has one row per place. Both show the temperature in the colour of its bathing level, how the water feels and the change since yesterday. In narrow rows, the change since yesterday is left out first. A reading that is a week old or older has its date instead of the change. With `trend: average` under `card`, they show the difference to the average instead. A tap opens the full card in a dialog.

<picture><source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/timmaurice/sea-temperatures/main/docs/screenshots/badges-dark.png"><img src="https://raw.githubusercontent.com/timmaurice/sea-temperatures/main/docs/screenshots/badges-light.png" alt="Three badges, each with a temperature, a name and how the water feels" width="430"></picture>

<picture><source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/timmaurice/sea-temperatures/main/docs/screenshots/small-card-dark.png"><img src="https://raw.githubusercontent.com/timmaurice/sea-temperatures/main/docs/screenshots/small-card-light.png" alt="The small card with one row for each of five places" width="500"></picture>

<picture><source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/timmaurice/sea-temperatures/main/docs/screenshots/dialog-dark.png"><img src="https://raw.githubusercontent.com/timmaurice/sea-temperatures/main/docs/screenshots/dialog-light.png" alt="The full card in a dialog over the dimmed dashboard" width="500"></picture>

```yaml
type: custom:sea-temperatures-tile-card
places:
  - sensor.seatemperatures_barcelona_today
  - sensor.seatemperatures_island_of_sylt_today
card:
  show_bathing: true
```

| Name        | Badge | Small card | Description                                                                                       |
| ----------- | :---: | :--------: | ------------------------------------------------------------------------------------------------- |
| `place`     |   ✓   |            | The entity or device ID of the place.                                                             |
| `places`    |       |     ✓      | The places, in the order of the rows, written as in the full card. Leave it out to show them all. |
| `name`      |   ✓   |            | Own name instead of the place's.                                                                  |
| `show_name` |   ✓   |            | `false` hides the name.                                                                           |
| `card`      |   ✓   |     ✓      | Options for the full card in the dialog, e.g. `show_bathing: true`.                               |

## Created Sensors

For each configured place, the following sensors will be created:

| Sensor              | Description                                    | Attributes                                                                                                                                                            | Example Value |
| :------------------ | :--------------------------------------------- | :-------------------------------------------------------------------------------------------------------------------------------------------------------------------- | :------------ |
| **Temperature**     | The latest sea temperature.                    | `yesterday`, `last_week`, `date`, `source`, `ice`, `average_min`, `average_max`, `average_avg`, `charts`, `place`, `country`, `area`, `lake`, `latitude`, `longitude` | `21.5 °C`     |
| **Air temperature** | How warm the air is now.                       | `time`                                                                                                                                                                | `13.7 °C`     |
| **Wave height**     | How high the waves are now. At the sea only.   | `direction` they come from in degrees, `period` in seconds, `time`                                                                                                    | `1.2 m`       |
| **Current**         | How fast the water is moving. At the sea only. | `direction` it flows to in degrees, `time`                                                                                                                            | `0.6 km/h`    |

`source` is where the temperature comes from: `NOAA`, `Alplakes` or `Open-Meteo`. It changes when Open-Meteo stands in for NOAA.

`lake` is the name of the lake, for places with values from Alplakes. The card shows it beside the name of the place.

`ice` is `true` when the source reports ice on the water: at least 15 % of the area at the sea, or any ice on a lake. It is missing where the source does not say.

`latitude` and `longitude` are those of the reading, which can be some kilometres from the place. With them, your places show up on Home Assistant's map. To take one off the map, turn off **Visible** in the settings of its temperature sensor.

Air temperature, waves and current are calculated by [Open-Meteo](https://open-meteo.com) (CC BY 4.0) for areas of several kilometres, at the point of the water reading. `time` is when they were like this; they are fetched together with the temperature. A place without a value there does not get the sensor. **Do not rely on waves and current for your safety:** a beach can have higher waves and dangerous rip currents.

The temperature sensor is named after its device class in your Home Assistant language, so it shows up as "Island of Sylt Temperature" in English and "Island of Sylt Temperatur" in German. Its icon is Home Assistant's default for temperature sensors. The entity IDs (`sensor.seatemperatures_<place>_today`, `_air`, `_waves` and `_current`) are the same in every language, and a rename or custom icon you set in the UI still takes precedence.

`last_year` has been replaced by the 10-year averages (minimum, maximum and mean of this calendar day in the last 10 years: `average_min`, `average_max`, `average_avg`).

The `charts` attribute holds the 30-day series as `charts.last_thirty` with `labels` and `series`. Labels are full ISO calendar dates (`YYYY-MM-DD`); earlier releases emitted `MM-DD`, which the card still accepts when reading a restored state.

<!-- ha-marketplace:exclude-start -->

## Development

<details>
<summary>Setting up the Dev Environment</summary>

This repository includes a standard Home Assistant Devcontainer.

1. Open the repository in VS Code and select "Reopen in Container".
2. The environment will automatically install Python dependencies and Pyrefly.
3. The frontend dependencies (`npm install`) will be automatically installed in the `/frontend` directory.
4. Building the card requires **Node 20 or newer**; the toolchain fails on Node 18.
5. To build the frontend card locally, run:

```bash
    npm run build
```

</details>

<details>
<summary>Running the end-to-end tests</summary>

The Playwright suite drives a real Home Assistant from this repository's `docker-compose.yml`
(port 8125). It works from a fresh clone and needs Docker, **Node 22 or newer** and outbound
network access (the config flow looks the place up at OpenStreetMap and NOAA):

```bash
npm ci
npx playwright install chromium
npm run build
npm run test:e2e
```

Global setup starts the container, onboards the test user and adds a config entry when the
instance has none. The same steps run in CI (job `e2e` in `.github/workflows/tests.yml`).

</details>

<details>
<summary>Updating the screenshots</summary>

The pictures in `docs/screenshots` show every version of the card in light and dark mode, with fixed demo data. With the same setup as for the end-to-end tests, this takes them all again:

```bash
npm run screenshots
```

</details>

<!-- ha-marketplace:exclude-end -->

## Contributions

Contributions are welcome! If you find a bug or have a feature request, please open an issue on the GitHub repository.

<details>
<summary>Contributing Translations</summary>

If you would like to contribute a new frontend translation:

1.  In the `frontend/src/translation` directory, copy `en.json` and rename it to your language code (e.g., `nl.json` for Dutch).
2.  Translate all the values in the new file.
3.  Import new file in `frontend/src/localize.ts` and add it to `translations` array.
4.  Submit a pull request with your changes.

</details>

---

For further assistance or to [report issues](https://github.com/timmaurice/sea-temperatures/issues), please visit the [GitHub repository](https://github.com/timmaurice/sea-temperatures).

## ☕ Support My Work

[<img src="https://cdn.buymeacoffee.com/buttons/v2/default-yellow.png" height="30" />](https://www.buymeacoffee.com/timmaurice)
