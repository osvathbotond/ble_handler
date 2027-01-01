import json
from pathlib import Path

from utils.device import Device


class Config:
    def __init__(self, path: str | Path) -> None:
        with open(path) as f:
            self.config = json.load(f)

    def get_devices(self) -> dict[str, Device]:
        self.devices = {
            mac: Device(mac, subconfig)
            for mac, subconfig in self.config["devices"].items()
        }

        for device in self.devices.values():
            for sender in device.sender_configs:
                if sender not in self.config["senders"]:
                    raise ValueError(f"Device {device.mac} requires sender {sender!r}")

        return self.devices
