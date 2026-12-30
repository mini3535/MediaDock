FROM python:3.12-slim-bookworm AS base
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
RUN mkdir /data && chown 10001:10001 /data && chmod 0700 /data

FROM base AS pocketbase-fetch
ARG TARGETARCH
WORKDIR /build
RUN set -eu; \
    case "$TARGETARCH" in \
        amd64) checksum=0e1f609158ed945f809f8a02ae012aa0427129c66ebb63c1aee76f2c0309373f ;; \
        arm64) checksum=d22c66ceb67ca92b7d767f36d826e848a276bcfa3c197ead20bf87c42208984f ;; \
        *) echo "Unsupported PocketBase architecture: $TARGETARCH" >&2; exit 1 ;; \
    esac; \
    python -c 'from urllib.request import urlretrieve; import sys; urlretrieve("https://github.com/pocketbase/pocketbase/releases/download/v0.40.6/pocketbase_0.40.6_linux_" + sys.argv[1] + ".zip", "pocketbase.zip")' "$TARGETARCH"; \
    echo "$checksum  pocketbase.zip" | sha256sum -c -; \
    python -c 'from zipfile import ZipFile; ZipFile("pocketbase.zip").extract("pocketbase")'; \
    chmod 0755 pocketbase

FROM base AS pocketbase
COPY --from=pocketbase-fetch /build/pocketbase /usr/local/bin/pocketbase
WORKDIR /app
COPY pocketbase/hooks/members.pb.js ./hooks/members.pb.js
COPY pocketbase/migrations/[0-9]*.js ./migrations/
COPY pocketbase/serve.py .
RUN chmod -R a+rX /app
USER 10001:10001
CMD ["python", "serve.py"]

FROM base AS mediadock
WORKDIR /app
COPY requirements.txt .
RUN python -m pip install --no-cache-dir -r requirements.txt
COPY mediadock ./mediadock
RUN chmod -R a+rX /app
USER 10001:10001
CMD ["python", "-m", "uvicorn", "mediadock.app:app", "--host", "0.0.0.0", "--port", "18115", "--workers", "1", "--limit-concurrency", "80", "--timeout-graceful-shutdown", "20", "--no-proxy-headers", "--no-access-log"]
