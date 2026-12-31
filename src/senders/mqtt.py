import json
import paho.mqtt.client as mqtt

from senders._abc import Sender
from receivers._abc import Receiver
from utils.plugin_manager import register_sender


@register_sender("mqtt")
class MqttSender(Sender):
    def setup(self, config: dict) -> None:
        address = config["address"]
        port = config["port"]
        username = config.get("username", None)
        password = config.get("password", None)

        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
        if username is not None and password is not None:
            self.client.username_pw_set(username, password)
        self.client.connect(address, port)
        self.client.loop_start()

    def teardown(self) -> None:
        try:
            self.client.disconnect()
        finally:
            self.client.loop_stop()

    def send_message(self, name: str, settings: dict, receiver: Receiver) -> None:
        result = self.client.publish(settings["topic"], json.dumps(receiver.to_json(name)))
        if result.rc != mqtt.MQTT_ERR_SUCCESS:
            raise RuntimeError(mqtt.error_string(result.rc))
