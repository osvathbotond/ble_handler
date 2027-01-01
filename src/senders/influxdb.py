from influxdb_client import InfluxDBClient
from influxdb_client import Point
from influxdb_client.client.write_api import SYNCHRONOUS

from decoders._abc import Reading
from senders._abc import Batch, Sender, batch_records
from utils.plugin_manager import register_sender


@register_sender("influxdb")
class InfluxDBSender(Sender):
    def setup(self, config: dict) -> None:
        address = config["address"]
        port = config["port"]
        token = config["token"]
        org = config["org"]
        self.bucket = config["bucket"]

        if address.startswith(("http://", "https://")):
            url = f"{address}:{port}"
        else:
            url = f"http://{address}:{port}"

        self.client = InfluxDBClient(url=url, token=token, org=org, timeout=10_000)
        self.write_api = self.client.write_api(write_options=SYNCHRONOUS)

    def teardown(self) -> None:
        self.client.close()

    def point(self, name: str, settings: dict, reading: Reading) -> Point:
        p = Point(settings["measurement"])

        for key, value in reading.to_json(name).items():
            match settings["typemap"][key]:
                case "time":
                    p.time(value, "s")
                case "tag":
                    p.tag(key, value)
                case "field":
                    p.field(key, value)
                case other:
                    raise ValueError(
                        f'Invalid option in typemap for device {name}: "{other}"'
                    )

        return p

    def send_message(self, name: str, settings: dict, reading: Reading) -> None:
        point = self.point(name, settings, reading)
        self.write_api.write(bucket=self.bucket, record=point)

    def send_batch(self, batch: Batch) -> None:
        points = list(batch_records(batch, self.point))
        if points:
            self.write_api.write(bucket=self.bucket, record=points)
