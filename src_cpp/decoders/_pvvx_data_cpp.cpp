#include <pybind11/pybind11.h>
#include <pybind11/stl.h>

#include <chrono>
#include <array>
#include <span>
#include <algorithm>

const uint8_t PVXX_MESSAGE_SIZE = 18;
const uint16_t PVXX_MESSAGE_UUID = 0x181A;
const size_t PVXX_STRUCT_SIZE = 11 * sizeof(uint8_t) + sizeof(int16_t) + 3 * sizeof(uint16_t);

uint32_t currentTime() {
    auto now = std::chrono::system_clock::now().time_since_epoch();
    return static_cast<uint32_t>(std::chrono::duration_cast<std::chrono::seconds>(now).count());
}

std::span<const unsigned char> asByteSpan(const pybind11::bytes& message) {
    const auto* data =
        reinterpret_cast<const unsigned char*>(PyBytes_AS_STRING(message.ptr()));
    return {data, static_cast<std::size_t>(PyBytes_GET_SIZE(message.ptr()))};
}

uint16_t readUint16LE(std::span<const unsigned char> data, size_t offset) {
    return data[offset] | (data[offset + 1] << 8);
}

bool isValidMessage(std::span<const unsigned char> data) {
    if (data.size() < PVXX_STRUCT_SIZE) {
        return false;
    }

    if (data[0] != PVXX_MESSAGE_SIZE) {
        return false;
    }

    if (data[1] != 0x16) {
        return false;
    }

    if (readUint16LE(data, 2) != PVXX_MESSAGE_UUID) {
        return false;
    }

    return true;
}

struct PVVXData {
    uint8_t                size;           // = 18
    uint8_t                uid;            // = 0x16, 16-bit UUID
    uint16_t               UUID;           // = 0x181A, GATT Service 0x181A Environmental Sensing
    std::array<uint8_t, 6> MAC;            // [0] - lo, .. [6] - hi digits
    int16_t                temperature;    // x 0.01 degree
    uint16_t               humidity;       // x 0.01 %
    uint16_t               battery_mv;     // mV
    uint8_t                battery_level;  // 0..100 %
    uint8_t                counter;        // measurement count
    uint8_t                flags;
    uint32_t               timestamp;
};

PVVXData PVVXDataFromMessage(const pybind11::bytes& message) {
    std::span<const unsigned char> data = asByteSpan(message);

    if (!isValidMessage(data)) {
        throw pybind11::value_error(
            "Expected a complete PVVX service data field (19 bytes, UUID 0x181A)");
    }

    PVVXData reading{};
    reading.size = data[0];
    reading.uid = data[1];
    reading.UUID = readUint16LE(data, 2);
    std::copy_n(data.begin() + 4, reading.MAC.size(), reading.MAC.begin());
    reading.temperature = static_cast<int16_t>(readUint16LE(data, 10));
    reading.humidity = readUint16LE(data, 12);
    reading.battery_mv = readUint16LE(data, 14);
    reading.battery_level = data[16];
    reading.counter = data[17];
    reading.flags = data[18];
    reading.timestamp = currentTime();

    return reading;
}

bool checkType(const pybind11::bytes& message) {
    return isValidMessage(asByteSpan(message));
}

pybind11::dict toJson(const PVVXData& data, const std::string& name) {
    using namespace pybind11::literals;  // to bring in the `_a` literal

    return pybind11::dict(
        "name"_a = name,
        "timestamp"_a = data.timestamp,
        "temperature_centi"_a = data.temperature,
        "humidity_centi"_a = data.humidity,
        "battery_percent"_a = data.battery_level,
        "battery_mv"_a = data.battery_mv,
        "counter"_a = data.counter,
        "flags"_a = data.flags);
}

PYBIND11_MODULE(_pvvx_data_cpp, m) {
    m.def("check_type", &checkType);
    m.def("decode", &PVVXDataFromMessage);

    pybind11::class_<PVVXData>(m, "PVVXData")
        .def("to_json", &toJson)
        .def_readonly("size", &PVVXData::size)
        .def_readonly("uid", &PVVXData::uid)
        .def_readonly("UUID", &PVVXData::UUID)
        .def_readonly("MAC", &PVVXData::MAC)
        .def_readonly("temperature", &PVVXData::temperature)
        .def_readonly("humidity", &PVVXData::humidity)
        .def_readonly("battery_mv", &PVVXData::battery_mv)
        .def_readonly("battery_level", &PVVXData::battery_level)
        .def_readonly("counter", &PVVXData::counter)
        .def_readonly("flags", &PVVXData::flags)
        .def_readonly("timestamp", &PVVXData::timestamp);
}
