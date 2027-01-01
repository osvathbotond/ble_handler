import json
import logging
import os
from contextlib import closing
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from math import isfinite
from time import sleep
from urllib.parse import urlsplit

from senders._abc import Batch, PermanentDeliveryError, Sender
from utils.plugin_manager import register_sender

logger = logging.getLogger(__name__)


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
        self.retries = config.get("retries", 2)
        if not isfinite(self.timeout) or self.timeout <= 0:
            raise ValueError("HTTP timeout must be a positive number of seconds")
        if type(self.retries) is not int or not 0 <= self.retries <= 5:
            raise ValueError("HTTP retries must be an integer from 0 to 5")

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
        self.send_payload(payload, name)

    def send_batch(self, batch: Batch) -> None:
        payloads = [payload for _, _, payload in batch]
        self.send_payload(payloads, f"batch of {len(batch)} readings")

    def send_payload(self, payload: dict | list[dict], description: str) -> None:
        # Serialize once so retries reuse the same records and measurement IDs.
        try:
            body = json.dumps(payload, allow_nan=False).encode()
        except (TypeError, ValueError) as exc:
            raise PermanentDeliveryError("Invalid HTTP payload") from exc
        for attempt in range(self.retries + 1):
            try:
                status = self.post(body)
            except (OSError, HTTPException):
                if attempt == self.retries:
                    raise
            else:
                if 200 <= status < 300:
                    return
                retryable = status in (408, 429) or 500 <= status < 600
                if not retryable:
                    raise PermanentDeliveryError(
                        f"HTTP sender received status {status}"
                    )
                if attempt == self.retries:
                    raise RuntimeError(f"HTTP sender received status {status}")

            logger.warning(
                "Retrying HTTP for %s (attempt %d)", description, attempt + 2
            )
            sleep(2**attempt)
