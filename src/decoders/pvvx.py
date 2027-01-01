from utils.plugin_manager import register_decoder

try:
    from decoders._pvvx_data_cpp import PVVXData, check_type, decode
except ModuleNotFoundError as error:
    if error.name != "decoders._pvvx_data_cpp":
        raise
    from decoders._pvvx_data_py import PVVXData, check_type, decode


@register_decoder("pvvx")
class PVVXDecoder:
    check_type = staticmethod(check_type)
    decode = staticmethod(decode)

    @staticmethod
    def dedup_key(reading: PVVXData) -> int:
        return reading.counter
