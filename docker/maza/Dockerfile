# Candidate receive adapter only. Native node administered separately.
FROM ubuntu:24.04 AS runtime
RUN apt-get update && apt-get install -y --no-install-recommends python3 python3-venv ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && python3 -m venv /opt/venv \
    && /opt/venv/bin/pip install --no-cache-dir aiohttp==3.14.5 \
    && groupadd -g 10001 maza && useradd -u 10001 -g 10001 -M -d /data maza \
    && install -d -o maza -g maza -m 0700 /data
WORKDIR /opt/bitcart
COPY daemons/maza_receive daemons/maza_receive
ENV PATH="/opt/venv/bin:$PATH" PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 MAZA_DATA_PATH=/data MAZA_PORT=5013
USER 10001:10001
EXPOSE 5013
VOLUME ["/data"]
ENTRYPOINT ["python", "-m", "daemons.maza_receive"]

FROM runtime AS acceptance
USER root
COPY .maza-docker-native/ /opt/maza-native/
COPY tests/native/maza_lab.py tests/native/maza_daemon_container.py tests/native/
RUN touch tests/__init__.py tests/native/__init__.py
ENV MAZA_NATIVE_LIBS=/opt/maza-native/lib MAZA_LAB_DAEMON=/opt/maza-native/mazad
RUN LD_LIBRARY_PATH=/opt/maza-native/lib ldd /opt/maza-native/mazad > /tmp/linked && if grep -q 'not found' /tmp/linked; then exit 1; fi
USER 10001:10001
ENTRYPOINT ["python", "-m", "tests.native.maza_daemon_container"]
