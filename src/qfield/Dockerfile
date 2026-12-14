ARG QFIELDCLOUD_TAG=26.31
FROM ghcr.io/opengisch/qfieldcloud-qgis:${QFIELDCLOUD_TAG} AS build
ENV UV_PYTHON_DOWNLOADS=never
USER root
RUN apt-get update --quiet \
    && DEBIAN_FRONTEND=noninteractive \
    apt-get install -y --quiet --no-install-recommends \
        "build-essential" \
        "libpq-dev" \
        "python3-dev" \
    && rm -rf /var/lib/apt/lists/*
# Upstream ships uv and installs QGIS + its deps into system Python, so the
# venv inherits system site-packages (qgis, requests, ...) and only adds ours.
RUN uv venv --system-site-packages --python /usr/bin/python3 /opt/venv \
    && uv pip install --python /opt/venv/bin/python --no-cache \
      # Not on PyPI, so pinned to a SHA
      git+https://github.com/opengisch/xlsform2qgis.git@f7fdecc1a0c0249aa56b2258158bd234f7e85010 \
      "psycopg[c]"


FROM ghcr.io/opengisch/qfieldcloud-qgis:${QFIELDCLOUD_TAG} AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONFAULTHANDLER=1 \
    VIRTUAL_ENV=/opt/venv \
    PATH="/opt/venv/bin:${PATH}"
USER root
# libpq5 (needed by psycopg's C extension) is already present as a QGIS dependency
RUN useradd -u 1001 -m -s /bin/false qgis \
    && mkdir -p /tmp/qgis_jobs /usr/src/app/packager \
    && chown qgis:qgis /tmp/qgis_jobs
COPY --from=build /opt/venv /opt/venv
COPY *.py /usr/src/app/packager/
USER qgis
CMD ["python3", "/usr/src/app/packager/server.py"]
