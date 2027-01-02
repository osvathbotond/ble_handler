ARG PYTHON_VERSION=3.13
FROM python:${PYTHON_VERSION}-slim-bookworm AS dependencies

RUN apt-get update \
    && apt-get install -y --no-install-recommends g++ git libbluetooth-dev \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt ./
RUN python3 -m pip install --no-cache-dir --target=/packages -r requirements.txt

FROM dependencies AS extensions
COPY build_cpp.sh ./
COPY src_cpp ./src_cpp
RUN PYTHONPATH=/packages ./build_cpp.sh /extensions

FROM python:${PYTHON_VERSION}-slim-bookworm
ARG PYTHON_VERSION

RUN apt-get update \
    && apt-get install -y --no-install-recommends libbluetooth3 libstdc++6 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY --from=dependencies /packages/ /usr/local/lib/python${PYTHON_VERSION}/site-packages/
COPY src ./src
COPY --from=extensions /extensions/ ./src/
COPY config.json ./

CMD ["python3", "src/main.py"]
