"""Constants for the Sea Temperature integration."""

DOMAIN = "seatemperatures"

CONF_CONTINENT = "continent"
CONF_COUNTRY = "country"
CONF_AREA = "area"
CONF_PLACE = "place"
CONF_DISPLAY_NAME = "display_name"
CONF_PLACE_ID = "place_id"
CONF_PATH = "path"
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
SOURCE_INFO_URL = "https://www.ncei.noaa.gov/products/optimum-interpolation-sst"

# Place search. Its usage policy allows one search per submit, but no search as
# you type.
SEARCH_URL = "https://nominatim.openstreetmap.org/search"

# The former data source. It redirects a location path to a page that states the
# coordinates, which is all that is still read from it.
LEGACY_BASE_URL = "https://seatemperatures.net"
DEFAULT_USER_AGENT = "HomeAssistant seatemperatures integration"
