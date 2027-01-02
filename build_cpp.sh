#!/bin/sh
set -eu

output_dir=${1:-src}
includes=$(python3 -m pybind11 --includes)
suffix=$(python3-config --extension-suffix)

# Module paths mirror src/ without the file extension.
set -- \
    decoders/_pvvx_data_cpp

for module in "$@"; do
    output="$output_dir/$module$suffix"
    mkdir -p "$(dirname "$output")"
    g++ -O3 -std=c++20 -fPIC $includes -Isrc_cpp/include -shared \
        "src_cpp/$module.cpp" -o "$output"
done
