import logging
from argparse import ArgumentParser
from pathlib import Path
from signal import SIGINT, SIGTERM, signal
from threading import Event, Thread
from time import monotonic
from types import FrameType

from decoders._abc import Decoder
from utils.bluetooth_utils import advertising_fields, scan
from utils.config_manager import Config
from utils.plugin_manager import (
    get_decoders,
    load_decoders,
    load_senders,
    load_translators,
    setup_senders,
    teardown_senders,
)

logger = logging.getLogger(__name__)


def find_field(data: bytes, decoder: type[Decoder]) -> bytes | None:
    for field in advertising_fields(data):
        if decoder.check_type(field):
            return field
    return None


class Main:
    def __init__(self, config_path: str | Path | None = None) -> None:
        if config_path is None:
            config_path = Path(__file__).resolve().parents[1] / "config.json"

        load_senders()
        load_decoders()
        load_translators()

        self.config = Config(config_path)
        self.devices = self.config.get_devices()

    def check_silence(self) -> None:
        now = monotonic()
        for device in self.devices.values():
            device.check_silence(now)

    def le_advertise_packet_handler(
        self, mac: str, adv_type: int, data: bytes, rssi: int
    ) -> None:
        device = self.devices[mac]
        field = find_field(data, device.decoder)
        if field is None:
            logger.debug("No %s field from %s", device.decoder_name, mac)
            return

        reading = device.decoder.decode(field)
        device.dispatch(reading)

    def main(self, stop_event: Event | None = None) -> int:
        try:
            setup_senders(self.config.config["senders"])
            options = {}
            for device in self.devices.values():
                if device.silence_sender is not None:
                    device.reset_silence()
                    options["check_silence"] = self.check_silence
            scan(
                self.le_advertise_packet_handler,
                stop_event,
                self.devices.keys(),
                **options,
            )
        except KeyboardInterrupt:
            pass
        finally:
            teardown_senders()

        return 0


class Discover:
    def __init__(self) -> None:
        load_decoders()

        self.devices: dict[str, str] = {}
        self.decoders: dict[str, type[Decoder]] = get_decoders()
        self.stop_event = Event()

    def le_advertise_packet_handler(
        self, mac: str, adv_type: int, data: bytes, rssi: int
    ) -> None:
        if mac not in self.devices:
            for name, decoder in self.decoders.items():
                if find_field(data, decoder) is not None:
                    self.devices[mac] = name
                    logger.info("Discovered %s device %s", name, mac)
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
        "-c",
        "--config",
        type=str,
        help="Config file (default: config.json in the project root)",
    )
    parser.add_argument(
        "-d", "--discover", action="store_true", help="Run in discovery mode"
    )
    parser.add_argument(
        "--log-level",
        type=str.upper,
        choices=["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"],
        default="INFO",
        help="Diagnostic log level (default: INFO)",
    )
    args = parser.parse_args()
    logging.basicConfig(
        level=args.log_level,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )

    stop_event = Event()

    def request_shutdown(signum: int, frame: FrameType | None) -> None:
        stop_event.set()

    signal(SIGINT, request_shutdown)
    signal(SIGTERM, request_shutdown)

    try:
        app = Discover() if args.discover else Main(args.config)
        exit_code = app.main(stop_event)
    except Exception:
        logger.exception("BLE handler failed")
        exit_code = 1
    raise SystemExit(exit_code)
