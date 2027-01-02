import logging
from collections.abc import Callable
from importlib import import_module
from pkgutil import walk_packages
from time import monotonic
from typing import TypeVar

import decoders
import senders
import translators
from decoders._abc import Decoder, Reading
from senders._abc import Sender
from translators import ReadingContext, Translator
from utils.sender_worker import (
    DEFAULT_QUEUE_LIMIT,
    SHUTDOWN_DELIVERY_SECONDS,
    SenderWorker,
)

logger = logging.getLogger(__name__)


_DECODERS: dict[str, type[Decoder]] = {}
_SENDERS: dict[str, Callable[[], Sender]] = {}
_TRANSLATORS: dict[str, tuple[str, Translator]] = {}
_WORKERS: dict[str, SenderWorker] = {}
DecoderClass = TypeVar("DecoderClass", bound=type[Decoder])
SenderType = TypeVar("SenderType", bound=Sender)


# Register
def register_decoder(name: str) -> Callable[[DecoderClass], DecoderClass]:
    def decorator(cls: DecoderClass) -> DecoderClass:
        _DECODERS[name] = cls
        return cls

    return decorator


def register_sender(name: str) -> Callable[[type[SenderType]], type[SenderType]]:
    def decorator(cls: type[SenderType]) -> type[SenderType]:
        _SENDERS[name] = cls
        return cls

    return decorator


def register_translator(name: str, source: str) -> Callable[[Translator], Translator]:
    def decorator(translate: Translator) -> Translator:
        _TRANSLATORS[name] = (source, translate)
        return translate

    return decorator


# Get
def get_decoder(name: str) -> type[Decoder]:
    if name in _DECODERS:
        return _DECODERS[name]
    else:
        options = ", ".join(f'"{k}"' for k in _DECODERS)
        raise KeyError(
            f'Decoder "{name}" is not available. Possible options are: {options}.'
        )


def get_sender(name: str, config: dict) -> Callable[[], Sender]:
    if not isinstance(config, dict):
        raise ValueError(f"Sender {name!r} requires an object")
    sender_type = config.get("type", name)
    if not isinstance(sender_type, str) or sender_type not in _SENDERS:
        raise ValueError(f"Sender {name!r} has unknown type {sender_type!r}")
    return _SENDERS[sender_type]


def get_translator(name: str, source: str) -> Translator:
    if name not in _TRANSLATORS:
        raise ValueError(f'Unknown translator "{name}"')
    expected, translate = _TRANSLATORS[name]
    if expected != source:
        raise ValueError(
            f'Translator "{name}" requires decoder "{expected}", got "{source}"'
        )
    return translate


def submit_message(
    sender_name: str,
    settings: dict,
    reading: Reading,
    context: ReadingContext,
    *,
    translator: Translator | None = None,
) -> None:
    _WORKERS[sender_name].submit(settings, reading, context, translator)


def submit_silence(sender: str, name: str, seconds: int) -> bool:
    return _WORKERS[sender].enqueue(
        name, {}, {"type": "silence", "seconds": seconds}, kind="alert"
    )


def get_decoders() -> dict[str, type[Decoder]]:
    return _DECODERS


def get_senders() -> dict[str, Callable[[], Sender]]:
    return _SENDERS


# Load
def load_decoders() -> None:
    for _, name, _ in walk_packages(decoders.__path__, f"{decoders.__name__}."):
        if name.rsplit(".", 1)[-1].startswith("_"):
            continue
        try:
            import_module(name)
        except Exception as err:
            logger.warning("Could not load decoder module %s: %s", name, err)


def load_senders() -> None:
    for _, name, _ in walk_packages(senders.__path__, f"{senders.__name__}."):
        try:
            import_module(name)
        except Exception as err:
            logger.warning("Could not load sender module %s: %s", name, err)


def load_translators() -> None:
    for _, name, _ in walk_packages(translators.__path__, f"{translators.__name__}."):
        try:
            import_module(name)
        except Exception as err:
            logger.warning("Could not load translator module %s: %s", name, err)


# Setup
def setup_senders(config: dict) -> None:
    if _WORKERS:
        raise RuntimeError("Senders are already running")

    try:
        for sender_name, settings in config.items():
            sender = get_sender(sender_name, settings)()
            options = settings.copy()
            options.pop("type", None)
            worker = SenderWorker(
                sender_name,
                sender,
                batch=options.pop("batch", None),
                snapshot=options.pop("snapshot", None),
                queue_limit=options.pop("queue_limit", DEFAULT_QUEUE_LIMIT),
            )
            if worker.snapshot and any(
                other.snapshot and other.snapshot.path == worker.snapshot.path
                for other in _WORKERS.values()
            ):
                raise ValueError(f"Duplicate snapshot path: {worker.snapshot.path}")
            sender.setup(options)
            try:
                worker.start()
            except BaseException:
                sender.teardown()
                raise
            _WORKERS[sender_name] = worker
            logger.info("Started sender %s", sender_name)
    except BaseException:
        teardown_senders()
        raise


# Teardown
def teardown_senders() -> None:
    deadline = monotonic() + SHUTDOWN_DELIVERY_SECONDS
    for worker in _WORKERS.values():
        worker.request_stop(deadline)
    errors = []
    for name, worker in _WORKERS.items():
        try:
            worker.join()
        except OSError as exc:
            errors.append(exc)
        try:
            worker.sender.teardown()
        except Exception:
            logger.exception("Failed to shut down sender %s", name)
        else:
            logger.info("Stopped sender %s", name)
    _WORKERS.clear()
    if errors:
        raise OSError("; ".join(str(error) for error in errors)) from errors[0]
