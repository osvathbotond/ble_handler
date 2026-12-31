from utils.plugin_manager import register_receiver

try:
    from receivers._pvvx_data_cpp import PVVXData
except ModuleNotFoundError as error:
    if error.name != "receivers._pvvx_data_cpp":
        raise
    from receivers._pvvx_data_py import PVVXData

register_receiver("pvvx")(PVVXData)
