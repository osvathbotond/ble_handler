from decoders.pvvx import PVVXData
from translators import ReadingContext
from utils.plugin_manager import register_translator


@register_translator("pvvx_d1", source="pvvx")
def pvvx_d1(reading: PVVXData, context: ReadingContext) -> dict:
    return {
        "id": context.measurement_id,
        "mac_address": context.mac,
        "observed_at": reading.timestamp,
        "temperature_centi": reading.temperature,
        "humidity_centi": reading.humidity,
        "battery_mv": reading.battery_mv,
        "battery_percent": reading.battery_level,
    }
