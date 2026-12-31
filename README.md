The purpose of this program is to catch BLE-advertised data from Xiaomi Mi Temperature and Humidity Monitor 2 devices with [pvxx's firmware](https://github.com/pvvx/ATC_MiThermometer) and send out the measured data as mqtt messages and/or insert them into databases. However, it is created with modularity in mind, as it has a plugin system for both the receivers (i.e. the binary message to data converters) and the senders (i.e. the data "broadcasters").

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

## Getting the devices' MAC address and receiver type
Run discovery from the repository root or from `/app` in the container.
```
python3 src/main.py -d
```

Note that `sudo` might be neccessary to have access to the bluetooth of your device.

## Setting up the `config.json`
There are two parts of the `config.json` file: `devices` and `senders`. In the `senders` section, you need to set up all of the senders you want to use. In the `devices` section, you need to set up all of your devices. Note that you can different senders for each device.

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

## Setting up a custom receiver and sender

You can create your own receiver and sender by creating the python code similar to the existing ones in the appropriate folder. `receivers/pvvx_data.py` and `cpp/pvvx_data.cpp` provides an example of how to setup a c++ python binding as well.

