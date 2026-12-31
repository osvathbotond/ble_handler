ARG PYTHON_VERSION=3.13
FROM python:${PYTHON_VERSION}-slim-bookworm AS build

RUN apt-get update \
    && apt-get install -y --no-install-recommends g++ git libbluetooth-dev \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt ./
RUN python3 -m pip install --no-cache-dir --target=/packages -r requirements.txt

COPY build.sh ./
COPY src ./src
RUN PYTHONPATH=/packages ./build.sh

FROM python:${PYTHON_VERSION}-slim-bookworm
ARG PYTHON_VERSION

RUN apt-get update \
    && apt-get install -y --no-install-recommends libbluetooth3 libstdc++6 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY --from=build /packages/ /usr/local/lib/python${PYTHON_VERSION}/site-packages/
COPY --from=build /app/src ./src
COPY config.json ./

CMD ["python3", "src/main.py"]
