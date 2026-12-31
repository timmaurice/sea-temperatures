"""Constants for the Sea Temperature integration."""

DOMAIN = "seatemperatures"

CONF_COUNTRY = "country"
CONF_AREA = "area"
CONF_PLACE = "place"
CONF_DISPLAY_NAME = "display_name"
CONF_PLACE_ID = "place_id"
CONF_PATH = "path"
# Where the readings come from; an entry without it reads NOAA.
CONF_SOURCE = "source"
SOURCE_ALPLAKES = "alplakes"
SOURCE_OPEN_METEO = "open_meteo"
# The sea from Open-Meteo, while NOAA cannot be reached.
SOURCE_OPEN_METEO_SEA = "open_meteo_sea"
# The Alplakes model of the lake.
CONF_LAKE = "lake"
# What the lake is called, by language ("EN", "DE", "FR", "IT").
CONF_LAKE_NAMES = "lake_names"
CONF_SCAN_INTERVAL_HOURS = "scan_interval_hours"

# Sea temperatures move by tenths of a degree a day, so two hours is generous
# already. The bounds exist to keep an options-flow typo from either hammering
# the site or letting a sensor go stale for days.
DEFAULT_SCAN_INTERVAL_HOURS = 2
MIN_SCAN_INTERVAL_HOURS = 1
MAX_SCAN_INTERVAL_HOURS = 24

# NOAA's daily sea surface temperature on a 0.25 degree grid (OISST v2.1). The
# preliminary dataset is two days behind; the final one two weeks, but goes back
# to 1981.
ERDDAP_URL = "https://coastwatch.pfeg.noaa.gov/erddap/griddap"
DATASET_RECENT = "ncdcOisst21NrtAgg_LonPM180"
DATASET_HISTORY = "ncdcOisst21Agg_LonPM180"
NOAA_INFO_URL = "https://www.ncei.noaa.gov/products/optimum-interpolation-sst"

# Alplakes (Eawag) simulates lakes in and around the Alps.
# The outline of every lake it simulates.
ALPLAKES_OUTLINES_URL = (
    "https://alplakes-eawag.s3.eu-central-1.amazonaws.com"
    "/static/website/metadata/master/lakes.geojson"
)
# The names of the lakes.
ALPLAKES_LAKES_URL = (
    "https://alplakes-eawag.s3.eu-central-1.amazonaws.com"
    "/static/website/metadata/master/list.json"
)
ALPLAKES_POINT_URL = "https://alplakes-api.eawag.ch/simulations/1d/point/simstrat"

# Open-Meteo serves the DWD ICON weather model, which has a lake model for every
# lake that fills a grid cell. There the surface temperature is that of the water.
OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"
OPEN_METEO_SEA_URL = "https://marine-api.open-meteo.com/v1/marine"
OPEN_METEO_ELEVATION_URL = "https://api.open-meteo.com/v1/elevation"

# What the sensor's source attribute says; None is NOAA.
SOURCE_NAMES = {
    None: "NOAA",
    SOURCE_ALPLAKES: "Alplakes",
    SOURCE_OPEN_METEO: "Open-Meteo",
    SOURCE_OPEN_METEO_SEA: "Open-Meteo",
}

# The licences of Alplakes and Open-Meteo ask for the credit.
ATTRIBUTIONS = {
    SOURCE_ALPLAKES: "Data: Alplakes, Eawag (CC BY 4.0)",
    SOURCE_OPEN_METEO: "Weather data by Open-Meteo.com (CC BY 4.0)",
    SOURCE_OPEN_METEO_SEA: "Weather data by Open-Meteo.com (CC BY 4.0)",
}
SOURCE_INFO_URLS = {
    SOURCE_ALPLAKES: "https://www.alplakes.eawag.ch",
    SOURCE_OPEN_METEO: "https://open-meteo.com",
    SOURCE_OPEN_METEO_SEA: "https://open-meteo.com",
}

# Place search. Its usage policy allows one search per submit, but no search as
# you type.
SEARCH_URL = "https://nominatim.openstreetmap.org/search"

# The former data source. It redirects a location path to a page that states the
# coordinates, which is all that is still read from it.
LEGACY_BASE_URL = "https://seatemperatures.net"
DEFAULT_USER_AGENT = "HomeAssistant seatemperatures integration"
