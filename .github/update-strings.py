"""Update strings.json and en.json from const.py."""

import json
import sys
from copy import deepcopy
from pathlib import Path

import homeassistant.helpers.config_validation as cv
import yaml

sys.path.append(str(Path(__file__).parent.parent))

from custom_components.adaptive_lighting import const

folder = Path("custom_components") / "adaptive_lighting"
strings_fname = folder / "strings.json"
en_fname = folder / "translations" / "en.json"
translation_fnames = (folder / "translations").glob("*.json")
with strings_fname.open() as f:
    strings = json.load(f)


def _partition_options(values):
    """Partition option translations into basic and advanced dictionaries."""
    basic = {
        key: values[key]
        for key, _, _ in const.VALIDATION_TUPLES
        if key in const.BASIC_OPTIONS and key in values
    }
    advanced = {
        key: values[key]
        for key, _, _ in const.VALIDATION_TUPLES
        if key not in const.BASIC_OPTIONS and key in values
    }
    return basic, advanced


def _migrate_translation_options(step):
    """Move translated advanced options under the advanced section."""
    sections = step.setdefault("sections", {})
    advanced = sections.setdefault("advanced", {})
    for key in ("data", "data_description"):
        values = {**advanced.get(key, {}), **step.get(key, {})}
        step[key], advanced[key] = _partition_options(values)


# Set "options"
data = {}
data_description = {}
for k, _, typ in const.VALIDATION_TUPLES:
    desc = const.DOCS[k]
    if len(desc) > 40 and typ not in (bool, cv.entity_ids):
        data[k] = k
        data_description[k] = desc
    else:
        data[k] = f"{k}: {desc}"
field_labels = {
    const.CONF_WEATHER_ENTITY: "Weather source",
    const.CONF_DAYLIGHT_REDUCTION: "Maximum daylight reduction",
    const.CONF_DAYLIGHT_MODE: "Daylight model (ALC)",
    const.CONF_BRIGHTNESS_TOLERANCE: "Brightness tolerance for redundant commands",
    const.CONF_MANUAL_BRIGHTNESS_THRESHOLD: "External manual brightness change threshold",
    const.CONF_DAYLIGHT_WINDOW_NORTH: "North-facing windows",
    const.CONF_DAYLIGHT_WINDOW_EAST: "East-facing windows",
    const.CONF_DAYLIGHT_WINDOW_SOUTH: "South-facing windows",
    const.CONF_DAYLIGHT_WINDOW_WEST: "West-facing windows",
    const.CONF_DAYLIGHT_SUN_WEIGHT: "Solar elevation weight",
    const.CONF_DAYLIGHT_CLOUD_WEIGHT: "Cloud cover weight",
    const.CONF_DAYLIGHT_FOG_WEIGHT: "Fog weight",
    const.CONF_DAYLIGHT_PRECIPITATION_WEIGHT: "Precipitation weight",
    const.CONF_DAYLIGHT_WEATHER_CURVE: "Cloud cover response curve",
    const.CONF_DAYLIGHT_FACADES: "Window directions",
    const.CONF_DAYLIGHT_CALIBRATION: "Lighting demand offset",
    const.CONF_DAYLIGHT_RESPONSE_UP: "Response when it gets darker",
    const.CONF_DAYLIGHT_RESPONSE_DOWN: "Response when it gets brighter",
    const.CONF_DAYLIGHT_MIN_FACTOR: "Minimum daylight factor",
    const.CONF_DAYLIGHT_MAX_FACTOR: "Maximum daylight factor",
    const.CONF_DAYLIGHT_FALLBACK_FACTOR: "Fallback daylight factor",
    const.CONF_DAYLIGHT_APPLY_TO_PROFILE: "Apply compensation to profile",
    const.CONF_AMBIENT_BASE_BRIGHTNESS: "Ambient · Base brightness",
    const.CONF_AMBIENT_RANGE: "Ambient · Maximum brightness change (percentage points)",
    const.CONF_AMBIENT_BASE_COLOR_TEMP: "Ambient · Base color temperature",
    const.CONF_AMBIENT_COLOR_RANGE: "Ambient · Maximum color temperature change",
    const.CONF_AMBIENT_LUX_REFERENCE: "Virtual · Daylight reference",
    const.CONF_AMBIENT_LUX_SMOOTHING: "Virtual · Smoothing time",
    const.CONF_AMBIENT_LUX_HYSTERESIS: "Virtual · Hysteresis",
}
ambient_labels = {
    "sun": "Sunlight",
    "cloud": "Cloud cover",
    "fog": "Fog",
    "precipitation": "Precipitation",
    "north": "North-facing windows",
    "east": "East-facing windows",
    "south": "South-facing windows",
    "west": "West-facing windows",
    "twilight": "Evening twilight",
    "morning": "Morning",
    "midday": "Midday",
    "evening": "Evening",
    "lux": "Estimated daylight",
    "uv": "UV index",
    "elevation": "Solar elevation",
    "sunrise": "Sunrise",
    "sunset": "Sunset",
}
for channel, weight_keys in (
    ("Brightness", const.AMBIENT_WEIGHT_KEYS),
    ("Color temperature", const.AMBIENT_COLOR_WEIGHT_KEYS),
):
    for signal, key in weight_keys.items():
        model = "Virtual" if signal == "lux" else "Ambient"
        field_labels[key] = f"{model} · {channel} · {ambient_labels[signal]}"
data.update(field_labels)
basic_data, advanced_data = _partition_options(data)
basic_descriptions, advanced_descriptions = _partition_options(data_description)
options_step = strings["options"]["step"]["init"]
options_step["data"] = basic_data
options_step["data_description"] = basic_descriptions
options_step["sections"] = {
    "advanced": {
        "name": "Advanced settings",
        "description": "Additional settings for fine-tuning Adaptive Lighting.",
        "data": advanced_data,
        "data_description": advanced_descriptions,
    },
}

# Set "services"
services_filename = Path("custom_components") / "adaptive_lighting" / "services.yaml"
with open(services_filename) as f:  # noqa: PTH123
    services = yaml.safe_load(f)
services_json = {}
for service_name, dct in services.items():
    services_json[service_name] = {
        "name": service_name,
        "description": dct["description"],
        "fields": {},
    }
    for field_name, field in dct["fields"].items():
        services_json[service_name]["fields"][field_name] = {
            "description": field["description"],
            "name": field_labels.get(field_name, field_name),
        }
strings["services"] = services_json

# Write changes to strings.json
with strings_fname.open("w") as f:
    json.dump(strings, f, indent=2, ensure_ascii=False)
    f.write("\n")

# Sync changes from strings.json to en.json
with en_fname.open() as f:
    en = json.load(f)

en["config"]["step"]["user"] = strings["config"]["step"]["user"]
en["options"]["step"]["init"] = deepcopy(options_step)
en["services"] = services_json
en["entity"] = strings["entity"]
en["selector"] = strings["selector"]
en["options"]["error"] = strings["options"]["error"]

with en_fname.open("w") as f:
    json.dump(en, f, indent=2, ensure_ascii=False)
    f.write("\n")

# Keep translated labels and descriptions when moving advanced options into a section.
for translation_fname in translation_fnames:
    if translation_fname == en_fname:
        continue
    with translation_fname.open() as f:
        translation = json.load(f)
    if "options" not in translation:
        continue
    _migrate_translation_options(translation["options"]["step"]["init"])
    with translation_fname.open("w") as f:
        json.dump(translation, f, indent=2, ensure_ascii=False)
        f.write("\n")
