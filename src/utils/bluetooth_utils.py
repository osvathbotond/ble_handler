"""Passive BLE scanning on Linux using legacy HCI advertising reports."""

import logging
from collections.abc import Callable, Collection, Iterator
from contextlib import closing
from select import select
from struct import Struct, pack
from threading import Event

logger = logging.getLogger(__name__)


HCI_EVENT = 0x04
LE_META_EVENT = 0x3E
LE_ADVERTISING_REPORT = 0x02
LE_CONTROL = 0x08
SET_SCAN_PARAMETERS = 0x000B
SET_SCAN_ENABLE = 0x000C

# Event type, address type (ignored), little-endian address, data length.
REPORT_HEADER = Struct("<Bx6sB")
Advertisement = tuple[str, int, bytes, int]


def format_mac(address: bytes) -> str:
    """Format a little-endian Bluetooth address in display order."""
    return address[::-1].hex(":").upper()


def parse_advertising_reports(packet: bytes) -> list[Advertisement]:
    """Return all reports in a complete HCI event, or [] for an invalid event."""
    if len(packet) < 5 or packet[:2] != bytes((HCI_EVENT, LE_META_EVENT)):
        return []
    if packet[2] != len(packet) - 3 or packet[3] != LE_ADVERTISING_REPORT:
        return []

    reports = []
    offset = 5
    for _ in range(packet[4]):
        if offset + REPORT_HEADER.size > len(packet):
            return []
        event_type, address, length = REPORT_HEADER.unpack_from(packet, offset)
        start = offset + REPORT_HEADER.size
        end = start + length
        if length > 31 or end >= len(packet):
            return []

        mac = format_mac(address)
        rssi = int.from_bytes(packet[end : end + 1], signed=True)
        reports.append((mac, event_type, packet[start:end], rssi))
        offset = end + 1

    return reports if offset == len(packet) else []


def advertising_fields(data: bytes) -> Iterator[bytes]:
    """Yield complete fields, including the length and type bytes."""
    offset = 0
    while offset < len(data):
        length = data[offset]
        end = offset + 1 + length
        if length == 0 or end > len(data):
            return
        yield data[offset:end]
        offset = end


def scan(
    handler: Callable[[str, int, bytes, int], None],
    stop_event: Event | None = None,
    mac_addr: Collection[str] | None = None,
    *,
    check_silence: Callable[[], None] | None = None,
) -> None:
    if stop_event is not None and stop_event.is_set():
        return

    import bluetooth._bluetooth as bluez

    with closing(bluez.hci_open_dev(0)) as sock:
        event_filter = bluez.hci_filter_new()
        bluez.hci_filter_set_ptype(event_filter, HCI_EVENT)
        bluez.hci_filter_set_event(event_filter, LE_META_EVENT)

        # Passive scan, continuous window, public address, accept all devices.
        params = pack("<BHHBB", 0, 0x0800, 0x0800, 0, 0)
        bluez.hci_send_cmd(sock, LE_CONTROL, SET_SCAN_PARAMETERS, params)
        bluez.hci_send_cmd(sock, LE_CONTROL, SET_SCAN_ENABLE, b"\x01\x00")
        try:
            sock.setsockopt(bluez.SOL_HCI, bluez.HCI_FILTER, event_filter)
            logger.info("Started BLE scan on hci0")
            while stop_event is None or not stop_event.is_set():
                if check_silence is not None:
                    check_silence()
                if (stop_event is not None or check_silence is not None) and not select(
                    [sock], [], [], 0.5
                )[0]:
                    continue

                # Three header bytes plus up to 255 bytes of event parameters.
                for mac, event_type, data, rssi in parse_advertising_reports(
                    sock.recv(258)
                ):
                    if mac_addr is not None and mac not in mac_addr:
                        continue
                    logger.debug("Advertisement from %s, RSSI %d dBm", mac, rssi)
                    try:
                        handler(mac, event_type, data, rssi)
                    except Exception:
                        logger.exception("Failed to process advertisement from %s", mac)
        finally:
            bluez.hci_send_cmd(sock, LE_CONTROL, SET_SCAN_ENABLE, b"\x00\x00")
            logger.info("Stopped BLE scan on hci0")
