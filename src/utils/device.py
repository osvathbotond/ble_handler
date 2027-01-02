import logging
from collections.abc import Callable, Hashable
from functools import partial
from time import monotonic
from uuid import uuid4

from decoders._abc import Decoder, Reading
from translators import ReadingContext
from utils.plugin_manager import (
    get_decoder,
    get_translator,
    submit_message,
    submit_silence,
)

logger = logging.getLogger(__name__)


class Device:
    def __init__(self, mac: str, config: dict) -> None:
        self.mac: str = mac
        self.name: str = config["name"]
        if "receiver" in config:
            raise ValueError(f"Device {mac}: replace 'receiver' with 'decoder'")
        if "decoder" not in config:
            raise ValueError(f"Device {mac} requires a 'decoder'")
        self.decoder_name: str = config["decoder"]
        self.decoder: type[Decoder] = get_decoder(self.decoder_name)
        self._dedup_key: Callable[[Reading], Hashable | None] | None = getattr(
            self.decoder, "dedup_key", None
        )
        self._last_key: Hashable | None = None
        self.sender_configs: dict = config["senders"]
        self.silence_sender: str | None = None
        self.silence_timeout = 0
        self.last_seen: float | None = None
        self.silent = False
        monitoring = config.get("monitoring", {})
        if not isinstance(monitoring, dict) or monitoring.keys() - {"silence"}:
            raise ValueError(f"Device {mac}: invalid monitoring settings")
        if "silence" in monitoring:
            rule = monitoring["silence"]
            if not isinstance(rule, dict) or rule.keys() != {
                "sender",
                "timeout_seconds",
            }:
                raise ValueError(
                    f"Device {mac}: silence requires sender and timeout_seconds"
                )
            sender = rule["sender"]
            timeout = rule["timeout_seconds"]
            if not isinstance(sender, str) or not sender:
                raise ValueError(f"Device {mac}: silence requires a sender name")
            if type(timeout) is not int or timeout <= 0:
                raise ValueError(
                    f"Device {mac}: timeout_seconds must be a positive integer"
                )
            self.silence_sender = sender
            self.silence_timeout = timeout

        self.senders: list[Callable[[Reading, ReadingContext], None]] = []
        for sender, settings in self.sender_configs.items():
            options = settings.copy()
            translator = None
            if "translator" in options:
                translator_name = options.pop("translator")
                translator = get_translator(translator_name, self.decoder_name)
            self.senders.append(
                partial(submit_message, sender, options, translator=translator)
            )

    def reset_silence(self, now: float | None = None) -> None:
        self.last_seen = now
        self.silent = False

    def check_silence(self, now: float) -> None:
        if self.silence_sender is None or self.silent:
            return
        if self.last_seen is None:
            self.last_seen = now
        if now - self.last_seen >= self.silence_timeout:
            self.silent = submit_silence(
                self.silence_sender, self.name, self.silence_timeout
            )

    def dispatch(self, reading: Reading) -> None:
        if self.silence_sender is not None:
            self.reset_silence(monotonic())
        if self._dedup_key is not None:
            key = self._dedup_key(reading)
            if key is not None and key == self._last_key:
                logger.debug("Skipping duplicate from %s (key %r)", self.mac, key)
                return
            self._last_key = key

        context = ReadingContext(
            mac=self.mac, name=self.name, measurement_id=str(uuid4())
        )
        for sender in self.senders:
            sender(reading, context)
