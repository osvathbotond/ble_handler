from signal import SIGINT, SIGTERM, signal
from threading import Thread
from threading import Event
from os.path import join
from os.path import dirname
from argparse import ArgumentParser

from utils.plugin_manager import load_senders
from utils.plugin_manager import load_receivers
from utils.plugin_manager import setup_senders
from utils.plugin_manager import teardown_senders
from utils.plugin_manager import get_receivers
from utils.config_manager import Config
from utils.bluetooth_utils import advertising_fields, scan
from receivers._abc import Receiver


def find_field(data: bytes, receiver: type[Receiver]) -> bytes | None:
    for field in advertising_fields(data):
        if receiver.check_type(field):
            return field
    return None


class Main:
    def __init__(self, config_path=None):
        if config_path is None:
            config_path = join(dirname(__file__), "config.json")

        load_senders()
        load_receivers()

        self.config = Config(config_path)
        self.devices = self.config.get_devices()

    def le_advertise_packet_handler(
        self, mac: str, adv_type: int, data: bytes, rssi: int
    ) -> None:
        device = self.devices[mac]
        field = find_field(data, device.receiver)
        if field is None:
            return

        res = device.receiver.from_message(field)
        for sender in device.senders:
            sender(res)

    def main(self, stop_event: Event | None = None) -> int:
        try:
            setup_senders(self.config.config["senders"])
            scan(self.le_advertise_packet_handler, stop_event, self.devices.keys())
        except KeyboardInterrupt:
            pass
        finally:
            teardown_senders()

        return 0


class Discover:
    def __init__(self) -> None:
        load_receivers()

        self.devices: dict[str, str] = {}
        self.receivers: dict[str, type[Receiver]] = get_receivers()
        self.stop_event = Event()

    def le_advertise_packet_handler(
        self, mac: str, adv_type: int, data: bytes, rssi: int
    ) -> None:
        if mac not in self.devices:
            for name, receiver in self.receivers.items():
                if find_field(data, receiver) is not None:
                    self.devices[mac] = name
                    break

    def log(self) -> None:
        while not self.stop_event.wait(10):
            print(self.devices)

    def main(self, stop_event: Event | None = None) -> int:
        self.stop_event.clear()
        thread_log = Thread(target=self.log)
        thread_log.start()
        try:
            scan(self.le_advertise_packet_handler, stop_event or self.stop_event)
        except KeyboardInterrupt:
            pass
        finally:
            self.stop_event.set()
            thread_log.join()

        return 0


if __name__ == "__main__":
    parser = ArgumentParser(description="Bluetooth LE Advertising Packet Handler")
    parser.add_argument(
        "-c", "--config", type=str, help="Path to the configuration file"
    )
    parser.add_argument(
        "-d", "--discover", action="store_true", help="Run in discovery mode"
    )
    args = parser.parse_args()

    stop_event = Event()

    def request_shutdown(signum, frame):
        stop_event.set()

    signal(SIGINT, request_shutdown)
    signal(SIGTERM, request_shutdown)
    app = Discover() if args.discover else Main(args.config)
    raise SystemExit(app.main(stop_event))
