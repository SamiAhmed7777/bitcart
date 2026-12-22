# Candidate receipt adapter image. Native node is administered separately.
FROM ubuntu:24.04 AS runtime
RUN apt-get update && apt-get install -y --no-install-recommends python3 python3-venv ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && python3 -m venv /opt/venv \
    && /opt/venv/bin/pip install --no-cache-dir aiohttp==3.14.5 \
    && groupadd -g 10001 tri && useradd -u 10001 -g 10001 -M -d /data tri \
    && install -d -o tri -g tri -m 0700 /data
WORKDIR /opt/bitcart
COPY daemons/tri_receive daemons/tri_receive
ENV PATH="/opt/venv/bin:$PATH" PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 TRI_DATA_PATH=/data TRI_PORT=5012
USER 10001:10001
EXPOSE 5012
VOLUME ["/data"]
ENTRYPOINT ["python", "-m", "daemons.tri_receive"]

# Native binary is built from the exact isolated fixture source by the CI job.
# This target never runs in a connected Docker network.
FROM runtime AS acceptance
USER root
COPY .tri-docker-native/ /opt/tri-native/
COPY tests/native/tri_lab.py tests/native/tri_daemon_container.py tests/native/
RUN ldd /opt/tri-native/trianglesd | tee /tmp/ldd
ENV LD_LIBRARY_PATH="/opt/tri-native/lib" TRI_LAB_DAEMON=/opt/tri-native/trianglesd
RUN ldd /opt/tri-native/trianglesd | grep -qv 'not found' && ! ldd /opt/tri-native/trianglesd | grep -q 'not found'
USER 10001:10001
ENTRYPOINT ["python", "-m", "tests.native.tri_daemon_container"]
