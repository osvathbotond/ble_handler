import json
import logging
from collections import defaultdict

from decoders._abc import Reading
from senders._abc import Batch, Sender, batch_records
from utils.plugin_manager import register_sender


logger = logging.getLogger(__name__)


@register_sender("file")
class FileSender(Sender):
    def setup(self, _: dict) -> None:
        self.files = {}

    def teardown(self) -> None:
        for file in self.files.values():
            file.close()

    def write(self, fn: str, text: str) -> None:
        if fn not in self.files:
            self.files[fn] = open(fn, "a")
        self.files[fn].write(text)

    def line(self, name: str, settings: dict, reading: Reading) -> tuple[str, str]:
        return settings["filename"], f"{json.dumps(reading.to_json(name))}\n"

    def send_message(self, name: str, settings: dict, reading: Reading) -> None:
        self.write(*self.line(name, settings, reading))

    def send_batch(self, batch: Batch) -> None:
        lines: dict[str, list[str]] = defaultdict(list)
        for filename, line in batch_records(batch, self.line):
            lines[filename].append(line)

        for filename, records in lines.items():
            try:
                self.write(filename, "".join(records))
            except OSError:
                logger.exception("Failed to write batch to %s", filename)
