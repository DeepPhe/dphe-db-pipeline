FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /usr/local/bin/uv

WORKDIR /build
COPY pyproject.toml uv.lock README.md LICENSE ./
RUN uv export --frozen --no-dev --no-emit-project -o requirements.txt \
    && pip install --no-cache-dir -r requirements.txt

COPY src ./src
RUN pip install --no-cache-dir --no-deps . && rm -rf /build

# Stage 3 writes its work files here: mount a host directory (-v /host/dir:/work).
WORKDIR /work
ENTRYPOINT ["dphe-pipeline"]
