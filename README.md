This gateway reads BLE advertisements from Xiaomi Mi Temperature and Humidity Monitor 2 devices running [PVVX firmware](https://github.com/pvvx/ATC_MiThermometer). Decoder plugins turn packets into readings. Optional translators adapt those readings for sender plugins such as MQTT, HTTP, and databases.

# How to use
## Installing the dependencies
The program requires `python3` with `pip`, `libbluetooth-dev` fir the bluetooth header and `git` for the `pybluez` pip package. Currently, the following python packages are required (they are listed in the requirements.txt as well):
- pybluez: To access bluetooth utilities from python
- paho-mqtt (optional): To send messages over mqtt
- pybind11 (optional): To build the optionel c++ python binding(s). Without building it, the code will fall back to pure python implementation.

Finally, the `build.sh` can build the optional c++ python binding(s).

## Running the tests

From the repository root, run the standard library test suite. It uses simulated BLE packets and senders, so it needs no Bluetooth adapter or external services.

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

The suite always exercises the Python decoder. With `pybind11` installed, build the C++ extension and rerun the suite to exercise both decoders.

```bash
./build.sh
```

## Docker container (optional)
The Docker image uses Python 3.13 on Debian Bookworm slim. The build stage compiles PyBluez and the C++ decoder for the target architecture. The runtime stage contains the app, Python packages, and shared libraries.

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
There are two parts of the `config.json` file: `devices` and `senders`. In the `senders` section, you need to set up all of the senders you want to use. In the `devices` section, you need to set up all of your devices. Note that you can different senders for each device.

## HTTP sender

The `http` sender posts one JSON object per reading. Copy `config.http.json` and replace the example URL with your endpoint. The example prints readings locally and sends the integer fields for a Cloudflare Worker that writes to D1. The Worker should resolve `mac_address` to `sensor_id` and treat a repeated measurement `id` as a successful delivery.

The top-level sender settings apply to all devices. Set `token_env` to the name of an environment variable containing a bearer token. This requires HTTPS. Omit `token_env` for an endpoint without authentication.

Each device can select an optional `translator` for each sender. Without one, the sender uses the reading's normal JSON. The example uses `pvvx_d1` for HTTP and leaves the print output in the usual format. Replace older HTTP `fields` settings with a named translator.

To add a translator, put a Python module in `src/translators/` and register a function with `@register_translator("name", source="pvvx")` from `utils.plugin_manager`. The function takes `(reading, context)` and returns the complete JSON-compatible dictionary. The gateway checks the source decoder at startup and calls the translator once per reading in the sender worker, before any retries.

The immutable `ReadingContext` from `translators` contains the configured device's `mac` and `name` and the reading's `measurement_id`. The gateway generates this UUID once per accepted reading and shares the context across senders.

The `pvvx_d1` translator returns the five measurement fields plus `mac_address` and `id` from the context. Remove the old `include_metadata` setting and select just `"translator": "pvvx_d1"` for the complete D1 record, as in `config.http.json`.

The default timeout is five seconds. Network failures and HTTP 408, 429 and 5xx responses trigger up to two retries with the same JSON body. Set `retries` from 0 to 5. Any 2xx response confirms delivery. After the last failed attempt, the worker logs the failure and continues with the next reading.

With `BLE_HTTP_TOKEN` exported in your shell, run the configured sender locally.

```bash
python3 src/main.py -c config.http.json
```

In Docker, pass the environment variable by name and mount the config.

```bash
docker run --rm --net=host -e BLE_HTTP_TOKEN -v "$PWD/config.http.json:/app/config.json:ro" ble_handler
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

Add a public module in `src/decoders/` and register the decoder class with `@register_decoder("name")` from `utils.plugin_manager`. The device's existing `receiver` config key selects that name. Discovery uses `check_type(field)` to recognize a BLE field. Normal operation calls `decode(field)` to return a reading with a `to_json(name)` method.

The PVVX decoder in `src/decoders/pvvx.py` selects either the native implementation in `src/cpp/pvvx_data.cpp` or the Python fallback in `src/decoders/_pvvx_data_py.py`. Add sender plugins under `src/senders/`.

