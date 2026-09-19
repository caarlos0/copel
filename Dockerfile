FROM python:3-alpine

# GoReleaser lays the build context out as <os>/<arch>/<artifact>.
ARG TARGETPLATFORM
COPY $TARGETPLATFORM/*.whl /tmp/
RUN pip install --no-cache-dir /tmp/*.whl && rm /tmp/*.whl

# Every command reads .env and writes copel.db in the working directory, so
# mount your data here: docker run -v "$PWD:/data" ghcr.io/caarlos0/copel
WORKDIR /data

ENTRYPOINT ["copel"]
