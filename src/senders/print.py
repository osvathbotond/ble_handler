from senders._abc import Sender
from utils.plugin_manager import register_sender


@register_sender("print")
class PrintSender(Sender):
    def setup(self, config: dict) -> None:
        return

    def teardown(self) -> None:
        return

    def send_message(self, name: str, settings: dict, payload: dict) -> None:
        print(payload, flush=True)

    def send_alert(self, name: str, alert: dict) -> None:
        print({"name": name, "alert": alert}, flush=True)
