FROM python:3.12-slim-bookworm AS base
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
RUN mkdir /data && chown 10001:10001 /data && chmod 0700 /data

FROM base AS pocketbase-fetch
ARG TARGETARCH
WORKDIR /build
COPY pocketbase/fetch.py ./fetch.py
RUN python fetch.py "$TARGETARCH"

FROM base AS pocketbase
COPY --from=pocketbase-fetch /build/pocketbase /usr/local/bin/pocketbase
WORKDIR /app
COPY pocketbase/hooks/members.pb.js ./hooks/members.pb.js
COPY pocketbase/migrations/[0-9]*.js ./migrations/
COPY pocketbase/serve.py .
COPY pocketbase/accounts.py .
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
