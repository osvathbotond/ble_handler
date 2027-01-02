import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile


class QueueSnapshot:
    def __init__(self, sender: str, config: dict, limit: int) -> None:
        if not isinstance(config, dict):
            raise ValueError(f"{sender} snapshot must be an object")
        path = config.get("path")
        if not isinstance(path, str) or not path.strip() or not Path(path).name:
            raise ValueError(f"{sender} snapshot requires a file path")
        self.path = Path(path).resolve()
        self.threshold = config.get("threshold", 50)
        if type(self.threshold) is not int or not 1 <= self.threshold <= limit:
            raise ValueError(
                f"{sender} snapshot threshold must be between 1 and {limit}"
            )
        self.sender = sender
        self.limit = limit

    def load(self) -> list[dict]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            data = self.path.read_bytes()
        except FileNotFoundError:
            return []
        try:
            document = json.loads(data)
            if (
                not isinstance(document, dict)
                or type(document.get("version")) is not int
                or document["version"] != 1
                or document.get("sender_id") != self.sender
            ):
                raise ValueError("invalid version or sender ID")
            records = document.get("pending")
            if not isinstance(records, list) or not records:
                raise ValueError("invalid pending queue size")
            if len(records) > self.limit:
                raise ValueError(
                    f"{len(records)} pending readings exceed queue_limit {self.limit}"
                )
            for record in records:
                if (
                    not isinstance(record, dict)
                    or record.keys() - {"kind"} != {"name", "settings", "payload"}
                    or record.get("kind", "reading") not in ("reading", "alert")
                    or not isinstance(record["name"], str)
                    or not isinstance(record["settings"], dict)
                    or not isinstance(record["payload"], dict)
                ):
                    raise ValueError("invalid pending reading")
            json.dumps(records, allow_nan=False)
            return records
        except (ValueError, RecursionError) as exc:
            raise ValueError(f"Invalid snapshot {self.path}: {exc}") from exc

    def save(self, records: list[dict]) -> None:
        document = {"version": 1, "sender_id": self.sender, "pending": records}
        data = json.dumps(document, allow_nan=False, separators=(",", ":")).encode()
        with NamedTemporaryFile(dir=self.path.parent, delete=False) as temporary:
            path = Path(temporary.name)
            try:
                temporary.write(data)
                temporary.flush()
                os.fsync(temporary.fileno())
                temporary.close()
                # Byte equality verifies the entire document, including record order.
                if path.read_bytes() != data:
                    raise OSError("Snapshot verification failed")
                os.replace(path, self.path)
                self.sync_directory()
            finally:
                path.unlink(missing_ok=True)

    def clear(self) -> None:
        self.path.unlink(missing_ok=True)
        self.sync_directory()

    def sync_directory(self) -> None:
        directory = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
