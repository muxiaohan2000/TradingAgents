# ── Stage 1: Build TA-Lib C library ──────────────────────────────────────────
FROM python:3.12-slim AS talib-builder

RUN apt-get update && apt-get install -y --no-install-recommends \
        gcc make wget ca-certificates libc6-dev file \
    && wget -q https://sourceforge.net/projects/ta-lib/files/ta-lib/0.4.0/ta-lib-0.4.0-src.tar.gz \
    && tar -xzf ta-lib-0.4.0-src.tar.gz \
    && cd ta-lib \
    && ./configure --prefix=/usr \
    && make -j"$(nproc)" CFLAGS="-O2 -Wno-implicit-function-declaration" \
    && make install \
    && cd .. && rm -rf ta-lib ta-lib-0.4.0-src.tar.gz

# ── Stage 2: Application image ────────────────────────────────────────────────
FROM python:3.12-slim

# Copy compiled TA-Lib shared library from builder stage
COPY --from=talib-builder /usr/lib/libta_lib* /usr/lib/
COPY --from=talib-builder /usr/include/ta-lib /usr/include/ta-lib

# Runtime deps needed by TA-Lib Python wrapper
RUN apt-get update && apt-get install -y --no-install-recommends \
        gcc \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Copy package definition and source first for pip layer caching.
# requirements.txt for this repo is just "." (install the local package),
# so pyproject.toml and the tradingagents package must be present.
COPY pyproject.toml .
COPY tradingagents/ tradingagents/
RUN pip install --no-cache-dir -e .

# Install Aegis-specific dependencies (httpx, telegram, apscheduler, aiosqlite, etc.)
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Install OpenSpace skill engine (Phase 7 — optional)
# Set build arg OPENSPACE_ENABLED=true to activate; omit it for standard VPS deploy.
# When enabled, the repo is cloned from GitHub at build time so no local copy is needed.
ARG OPENSPACE_ENABLED=false
RUN if [ "$OPENSPACE_ENABLED" = "true" ]; then \
        apt-get update && apt-get install -y --no-install-recommends git && \
        rm -rf /var/lib/apt/lists/* && \
        git clone --depth 1 https://github.com/TauricResearch/OpenSpace.git OpenSpace && \
        pip install --no-cache-dir -e ./OpenSpace; \
    fi

# Copy the rest of the application
COPY . .

# Data directory for SQLite DB (mount as volume in production)
RUN mkdir -p /app/data

CMD ["python", "main.py"]
