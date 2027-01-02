import re
from math import isfinite

from senders._abc import PermanentDeliveryError
from senders._json_post import JsonPostSender
from utils.plugin_manager import register_sender


def number(value: object) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not isfinite(value)
    ):
        raise PermanentDeliveryError("ntfy requires finite numeric values")
    return value


@register_sender("ntfy")
class NtfySender(JsonPostSender):
    def setup(self, config: dict) -> None:
        topic = config.get("topic")
        if not isinstance(topic, str) or not re.fullmatch(
            r"[a-zA-Z0-9_-]{1,64}", topic
        ):
            raise ValueError("Invalid ntfy topic")
        self.topic = topic
        self.active: set[tuple[str, str, str, float, float]] = set()
        super().setup({"url": "https://ntfy.sh/", **config})

    def send_alert(self, name: str, alert: dict) -> None:
        if (
            alert.get("type") != "silence"
            or type(alert.get("seconds")) is not int
            or alert["seconds"] <= 0
        ):
            raise PermanentDeliveryError("Invalid ntfy alert")
        self.send_payload(
            {
                "topic": self.topic,
                "title": f"{name}: sensor silent",
                "message": f"No readings for at least {alert['seconds']} seconds",
            }
        )

    def send_message(self, name: str, settings: dict, payload: dict) -> None:
        alerts = settings.get("alerts")
        if not isinstance(alerts, list) or not alerts:
            raise PermanentDeliveryError("ntfy requires a nonempty alerts list")
        for rule in alerts:
            if not isinstance(rule, dict):
                raise PermanentDeliveryError("Invalid ntfy alert")
            field = rule.get("field")
            direction = rule.get("direction")
            if not isinstance(field, str) or direction not in ("high", "low"):
                raise PermanentDeliveryError(
                    "ntfy requires a field and high or low direction"
                )
            value = number(payload.get(field))
            threshold = number(rule.get("threshold"))
            hysteresis = number(rule.get("hysteresis", 0))
            if hysteresis < 0:
                raise PermanentDeliveryError("ntfy hysteresis must be nonnegative")

            key = (name, field, direction, threshold, hysteresis)
            high = direction == "high"
            if key in self.active:
                recovered = (
                    value < threshold - hysteresis
                    if high
                    else value > threshold + hysteresis
                )
                if recovered:
                    self.active.remove(key)
                continue

            triggered = value >= threshold if high else value <= threshold
            if triggered:
                self.send_payload(
                    {
                        "topic": self.topic,
                        "title": f"{name}: {direction} {field}",
                        "message": f"{field} is {value} (threshold {threshold})",
                    }
                )
                self.active.add(key)
