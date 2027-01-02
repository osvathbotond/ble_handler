This gateway reads BLE advertisements from Xiaomi Mi Temperature and Humidity Monitor 2 devices running [PVVX firmware](https://github.com/pvvx/ATC_MiThermometer). Decoder plugins turn packets into readings. Optional translators adapt those readings for sender plugins such as MQTT, HTTP, and databases.

# How to use
## Installing the dependencies
The program requires `python3` with `pip`, `libbluetooth-dev` fir the bluetooth header and `git` for the `pybluez` pip package. Currently, the following python packages are required (they are listed in the requirements.txt as well):
- pybluez: To access bluetooth utilities from python
- paho-mqtt (optional): To send messages over mqtt
- pybind11 (optional): To build the optionel c++ python binding(s). Without building it, the code will fall back to pure python implementation.

Run `./build_cpp.sh` from the repository root to compile the optional C++ extensions into `src/`. For a new extension, mirror its Python module path under `src_cpp/` and add the path without `.cpp` to the module list in `build_cpp.sh`. Shared headers can go in `src_cpp/include/`. Pass an output directory to write the compiled modules there instead.

## Running the tests

From the repository root, run the standard library test suite. It uses simulated BLE packets and senders, so it needs no Bluetooth adapter or external services.

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

The suite always exercises the Python decoder. With `pybind11` installed, build the C++ extension and rerun the suite to exercise both decoders.

```bash
./build_cpp.sh
```

## Docker container (optional)
The Docker image uses Python 3.13 on Debian Bookworm slim. The dependencies stage installs Python packages including PyBluez. The extensions stage compiles the C++ modules for the target architecture. Docker can reuse that stage when only Python files or configuration change.

On a Raspberry Pi 4, 5, or Zero 2 W, build on the device to match its OS architecture automatically. Use `linux/arm64` for a 64-bit OS or `linux/arm/v7` for a 32-bit ARMv7 OS when cross-building with Docker Buildx.

Build the image from the repository root.
```
docker build -t ble_handler .
```
and start it by running
```
docker run --rm -ti --net=host ble_handler:latest bash
```

Note that `sudo` might be neccessary (for both `docker build` and `docker run`) to have access to the bluetooth of your device.

## Getting the devices' MAC address and decoder type
Run discovery from the repository root or from `/app` in the container.
```
python3 src/main.py -d
```

Note that `sudo` might be neccessary to have access to the bluetooth of your device.

## Setting up the `config.json`
Define each destination under the top-level `senders` key. The key names the instance, and `type` selects its plugin. When `type` is omitted, the instance name selects the plugin as before. Each instance has its own worker, queue, retry schedule and optional snapshot file.

Under each device's `senders` key, reference the instance names and set device-specific options such as the translator. For example, `config.ntfy.json` routes readings to two instances of the `ntfy` plugin named `battery` and `climate`.

## Batching

By default, each sender delivers readings immediately. To enable batching, add a `batch` object to that sender in the top-level `senders` section. This example batches HTTP readings from all devices while print stays immediate.

```json
{
  "senders": {
    "print": {},
    "http": {
      "url": "https://example.com/measurements",
      "token_env": "BLE_HTTP_TOKEN",
      "batch": {
        "size": 10,
        "timeout_seconds": 30
      }
    }
  }
}
```

The worker sends a batch when it reaches `size` or when `timeout_seconds` elapses from the first reading, whichever comes first. It also flushes a partial batch on clean shutdown. The defaults are 10 readings and 30 seconds. Use a positive integer size and a positive timeout in seconds.

Each worker retries failed deliveries in order, waiting 1, 2, 4, 8, 16, 32 and then 60 seconds between attempts. Each retry selects the oldest pending readings up to the batch size, including new arrivals if space permits. Set `queue_limit` in a sender's top-level settings to a positive integer. The default is 1,000 pending readings per sender, including those in flight. Once full, the worker drops new arrivals. Shutdown interrupts retry waits and attempts to flush queued readings. Retrying a partially delivered batch can duplicate records.

Each batch entry contains the device name, its sender settings, and the payload dictionary. HTTP posts one JSON array, MongoDB uses `insert_many()`, and InfluxDB submits a list of points in one write call. The file sender groups readings by filename and writes one block of newline-delimited JSON per file.

For senders using the default `send_batch(batch)`, the worker calls `send_message()` for each entry and retries failed readings individually. MQTT uses this behavior to preserve individual messages and topics. Print also uses it to keep one reading per line. If you enable batching for a sender that uses this default, the gateway warns at startup that it will buffer readings and send them individually.

## Queue snapshots

To persist pending readings, add a `snapshot` object to the sender's top-level settings. Use a unique file path in a writable directory that survives restarts. The temperature Compose setup mounts `./state` at `/var/lib/ble_handler`.

```json
{
  "queue_limit": 12000,
  "snapshot": {
    "path": "/var/lib/ble_handler/http.json",
    "threshold": 50
  }
}
```

The worker saves the whole pending queue at 50, 100, 150 readings and so on. The threshold defaults to 50 and accepts integers from 1 through the sender's queue limit. A jump across several thresholds produces one save. The worker verifies the new file before replacing the old one, retries failed writes after five seconds, and deletes the file when the queue drains. An arrival during retry backoff can trigger a save without shortening the backoff. A send already in progress can delay a save.

On startup, the worker validates the snapshot and immediately replays saved readings oldest first. An invalid file or a snapshot larger than the configured queue limit stops startup and stays in place. A sudden reboot can lose readings added since the last save. A partially delivered snapshot can replay accepted readings, so use stable measurement IDs and deduplicate them at the receiver.

On clean shutdown, senders share an eight-second delivery budget. HTTP caps each new request timeout by the remaining budget. A sender with snapshots enabled makes one final pass, stopping at the first temporary failure or when the budget expires, then saves any remaining readings regardless of the threshold. A request already in progress can outlast the deadline. Without snapshots, undelivered readings are lost on exit.

## HTTP sender

The `http` sender posts one JSON object per reading by default. With batching enabled, it posts a JSON array, even for a single reading. Configure the endpoint to accept arrays before enabling batching. Copy `config.http.json` and replace the example URL with your endpoint. The example prints readings locally and sends the integer fields for a Cloudflare Worker that writes to D1. The Worker should resolve `mac_address` to `sensor_id` and treat a repeated measurement `id` as a successful delivery.

The top-level sender settings apply to all devices. Set `token_env` to the name of an environment variable containing a bearer token. This requires HTTPS. Omit `token_env` for an endpoint without authentication.

Each device can select an optional `translator` for each sender. Without one, the sender uses the reading's normal JSON. The example uses `pvvx_d1` for HTTP and leaves the print output in the usual format. Replace older HTTP `fields` settings with a named translator.

PVVX sends raw integers by default. For example, 26.08 °C and 49.98% appear as `temperature_centi: 2608` and `humidity_centi: 4998`. The other fields are `name`, `timestamp`, `battery_percent`, `battery_mv`, `counter`, and `flags`. Remove the old `pvvx_raw` translator setting to use this format.

Set `"translator": "pvvx_minimal"` in a device's sender settings for the original five fields. This format uses `temperature` in °C, `humidity` in percent, `battery` in percent, `name`, and `timestamp`. The print examples use this translator.

To add a translator, put a Python module in `src/translators/` and register a function with `@register_translator("name", source="pvvx")` from `utils.plugin_manager`. The function takes `(reading, context)` and returns the complete JSON-compatible dictionary. The gateway checks the source decoder at startup and calls the translator once per reading on the BLE scan thread before enqueueing it. Sender settings and payloads must round-trip through JSON without changing values. If preparation or validation fails, the gateway logs the error and skips that reading for the affected sender.

The immutable `ReadingContext` from `translators` contains the configured device's `mac` and `name` and the reading's `measurement_id`. The gateway generates this UUID once per accepted reading and shares the context across senders.

The `pvvx_d1` translator returns the five measurement fields plus `mac_address` and `id` from the context. Remove the old `include_metadata` setting and select just `"translator": "pvvx_d1"` for the complete D1 record, as in `config.http.json`.

The default timeout is five seconds. Each attempt makes one HTTP request. The worker retries network failures and HTTP 408, 429 and 5xx responses. The legacy HTTP `retries` option is ignored. Any 2xx response confirms delivery. Other HTTP statuses and invalid JSON payloads are permanent failures.

With `BLE_HTTP_TOKEN` exported in your shell, run the configured sender locally.

```bash
python3 src/main.py -c config.http.json
```

In Docker, pass the environment variable by name and mount the config.

```bash
docker run --rm --net=host -e BLE_HTTP_TOKEN -v "$PWD/config.http.json:/app/config.json:ro" ble_handler
```

## ntfy alerts

Use `config.ntfy.json` with your device MAC, a unique name per device and your subscribed topics. The example sends battery alerts to `sensor-battery` and temperature and humidity alerts to `room-climate`. Set `BLE_NTFY_TOKEN` to your access token. The sender posts JSON to `https://ntfy.sh/` by default. For a self-hosted server, set `url` to its root URL on each ntfy instance.

Each device's `alerts` list uses numeric fields and units from its translated payload. A high alert fires at or above the threshold and rearms below the threshold minus hysteresis. A low alert fires at or below the threshold and rearms above the threshold plus hysteresis. Hysteresis defaults to zero.

The example alerts at 30 °C and rearms below 29 °C. Humidity alerts fire at 70% and rearm below 65%. The battery alert fires at 15% or lower and rearms above 20%. Each rule sends one notification per episode. Active alerts are held in memory, so a reading that triggers a rule after restart sends a new notification.

To detect missing readings, add `monitoring` alongside a device's `senders`. The silence rule references a top-level sender that supports alerts, such as ntfy, and works independently of the device's translators and measurement alerts. For example, this sends a notification after five minutes of silence.

```json
{
    "monitoring": {
        "silence": {"sender": "battery", "timeout_seconds": 300}
    }
}
```

The timer starts when scanning begins and resets on every successfully decoded packet, including duplicates. The gateway queues one notification per silent period. A new reading rearms the timer.

For local monitoring, `print` writes the device name and alert to standard output. The `nothing` sender accepts and discards alerts.

```sh
python3 src/main.py -c config.ntfy.json
```

## Running the program
Start the gateway from the repository root or from `/app` in the container.
```
python3 src/main.py
```

By default, the gateway reads `config.json` one directory above `src/`, regardless of the current working directory. Use `-c` to select another file.

```bash
python3 src/main.py -c config.json
```
Note that `sudo` might be neccessary to have access to the bluetooth of your device.

## Setting up a custom decoder and sender

Each device selects its decoder with a setting such as `"decoder": "pvvx"`. In older configs, rename `receiver` to `decoder` for every device.

Add a public module in `src/decoders/` and register the decoder class with `@register_decoder("name")` from `utils.plugin_manager`. Discovery uses `check_type(field)` to recognize a BLE field. Normal operation calls `decode(field)` to return a reading with a `to_json(name)` method.

Decoders can define an optional static method `dedup_key(reading)` that returns a hashable measurement key. Each device skips consecutive readings with the same key. Returning `None` forwards the reading and resets the comparison. A decoder without this method forwards every reading.

The PVVX decoder in `src/decoders/pvvx.py` uses the measurement counter as its key for both the native implementation in `src_cpp/decoders/_pvvx_data_cpp.cpp` and the Python fallback in `src/decoders/_pvvx_data_py.py`.

Add sender plugins under `src/senders/`. The gateway builds the payload once before enqueueing it using the configured translator or `reading.to_json(context.name)`. Implement `send_message(name, settings, payload)` with a dictionary as the third argument. For bulk delivery, `send_batch(batch)` receives a list of those same triples. Raise an exception to trigger retries or `PermanentDeliveryError` from `senders._abc` to skip an undeliverable payload.

To support monitoring, override `send_alert(name, alert)`. A silence alert contains `{"type": "silence", "seconds": 300}` for a five-minute timeout. Alerts share the sender's queue, retry policy and snapshot. The worker delivers each alert separately and preserves queue order across measurement batches.

