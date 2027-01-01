from decoders.pvvx import PVVXData
from translators import ReadingContext
from utils.plugin_manager import register_translator


@register_translator("pvvx_minimal", source="pvvx")
def pvvx_minimal(reading: PVVXData, context: ReadingContext) -> dict:
    return {
        "name": context.name,
        "timestamp": reading.timestamp,
        "temperature": reading.temperature / 100,
        "humidity": reading.humidity / 100,
        "battery": reading.battery_level,
    }
