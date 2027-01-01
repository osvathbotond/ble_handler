import json
from collections import defaultdict
from typing import TextIO

from senders._abc import Batch, Sender, batch_records
from utils.plugin_manager import register_sender


@register_sender("file")
class FileSender(Sender):
    def setup(self, config: dict) -> None:
        self.files: dict[str, TextIO] = {}

    def teardown(self) -> None:
        for file in self.files.values():
            file.close()

    def write(self, fn: str, text: str) -> None:
        if fn not in self.files:
            self.files[fn] = open(fn, "a")
        self.files[fn].write(text)

    def line(self, name: str, settings: dict, payload: dict) -> tuple[str, str]:
        return settings["filename"], f"{json.dumps(payload)}\n"

    def send_message(self, name: str, settings: dict, payload: dict) -> None:
        self.write(*self.line(name, settings, payload))

    def send_batch(self, batch: Batch) -> None:
        lines: dict[str, list[str]] = defaultdict(list)
        for filename, line in batch_records(batch, self.line):
            lines[filename].append(line)

        for filename, records in lines.items():
            self.write(filename, "".join(records))
