import json
import os
from contextlib import closing
from http.client import HTTPConnection, HTTPSConnection
from math import isfinite
from urllib.parse import urlsplit

from senders._abc import Batch, PermanentDeliveryError, Sender
from utils.plugin_manager import register_sender


@register_sender("http")
class HttpSender(Sender):
    def setup(self, config: dict) -> None:
        url = urlsplit(config["url"])
        if url.scheme not in ("http", "https") or not url.hostname:
            raise ValueError("HTTP sender requires an HTTP or HTTPS URL")
        if url.username is not None or url.fragment:
            raise ValueError("HTTP sender URL cannot contain credentials or a fragment")
        self.connection = HTTPSConnection if url.scheme == "https" else HTTPConnection
        self.host = url.hostname
        self.port = url.port
        self.path = url.path or "/"
        if url.query:
            self.path += "?" + url.query

        self.timeout = config.get("timeout", 5)
        if not isfinite(self.timeout) or self.timeout <= 0:
            raise ValueError("HTTP timeout must be a positive number of seconds")

        self.headers = {"Content-Type": "application/json"}
        if "token_env" in config:
            if url.scheme != "https":
                raise ValueError("HTTP sender requires HTTPS for bearer tokens")
            env = config["token_env"]
            token = os.environ.get(env)
            if not token:
                raise ValueError(f"Missing HTTP bearer token in {env}")
            self.headers["Authorization"] = f"Bearer {token}"

    def teardown(self) -> None:
        self.headers = {}

    def post(self, body: bytes) -> int:
        with closing(
            self.connection(self.host, self.port, timeout=self.timeout)
        ) as connection:
            connection.request("POST", self.path, body, self.headers)
            with connection.getresponse() as response:
                return response.status

    def send_message(self, name: str, settings: dict, payload: dict) -> None:
        self.send_payload(payload)

    def send_batch(self, batch: Batch) -> None:
        payloads = [payload for _, _, payload in batch]
        self.send_payload(payloads)

    def send_payload(self, payload: dict | list[dict]) -> None:
        try:
            body = json.dumps(payload, allow_nan=False).encode()
        except (TypeError, ValueError) as exc:
            raise PermanentDeliveryError("Invalid HTTP payload") from exc
        status = self.post(body)
        if 200 <= status < 300:
            return
        if status in (408, 429) or 500 <= status < 600:
            raise RuntimeError(f"HTTP sender received status {status}")
        raise PermanentDeliveryError(f"HTTP sender received status {status}")
