# syntax=docker/dockerfile:1
# RegionPulse local lab in one container: router + status page, two simulated regions, synthetic
# services and the operator console. Everything is simulated; the container makes no cloud calls.
#
#   docker compose up --build           -> http://127.0.0.1:8740 (status page)
#                                          http://127.0.0.1:8749/console (operator console)
FROM python:3.12-slim AS build
WORKDIR /src
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
# Optional: behind a TLS-inspecting proxy, pass its CA as a build secret (never stored in a layer):
#   docker build --secret id=pip_ca,src=/path/to/ca.pem .
RUN --mount=type=secret,id=pip_ca,required=false \
    if [ -f /run/secrets/pip_ca ]; then export PIP_CERT=/run/secrets/pip_ca; fi; \
    pip wheel --no-cache-dir --wheel-dir /wheels .

FROM python:3.12-slim AS app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
WORKDIR /app
COPY --from=build /wheels /wheels
RUN pip install --no-cache-dir --no-index /wheels/*.whl && rm -rf /wheels \
 && useradd --create-home --uid 10001 pulse \
 && mkdir -p /data && chown pulse /data
COPY examples ./examples
COPY infra ./infra
USER pulse
VOLUME ["/data"]
EXPOSE 8740 8741 8742 8743 8744 8749
HEALTHCHECK --interval=15s --timeout=3s --start-period=10s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8740/v1/status', timeout=2)"
# Binds 0.0.0.0 inside the container only; compose publishes every port on 127.0.0.1.
ENTRYPOINT ["regionpulse"]
CMD ["local", "up", "--manifest", "examples/local-live.json", "--data-dir", "/data", "--seed-days", "7", "--bind", "0.0.0.0"]
