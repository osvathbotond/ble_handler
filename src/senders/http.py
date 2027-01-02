from senders._abc import Batch
from senders._json_post import JsonPostSender
from utils.plugin_manager import register_sender


@register_sender("http")
class HttpSender(JsonPostSender):
    def send_message(self, name: str, settings: dict, payload: dict) -> None:
        self.send_payload(payload)

    def send_batch(self, batch: Batch) -> None:
        payloads = [payload for _, _, payload in batch]
        self.send_payload(payloads)
