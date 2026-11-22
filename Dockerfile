# Toolchain image for the chat agent. The VS Code extension runs
# `python -m src.chat_server` in here (repo mounted at /app, the user's folder
# at /workspace), so generated tests are built and measured with one fixed
# Linux toolchain instead of whatever the host happens to have.
FROM ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential \
        ca-certificates \
        cmake \
        g++ \
        gcc \
        git \
        lcov \
        libgmock-dev \
        libgtest-dev \
        make \
        ninja-build \
        pkg-config \
        python3 \
        python3-pip \
        python3-venv \
    && rm -rf /var/lib/apt/lists/*

# Ubuntu ships GoogleTest as sources plus prebuilt archives; building and
# installing them explicitly guarantees -lgtest/-lgmock resolve.
RUN cmake -S /usr/src/googletest -B /tmp/gtest-build -DCMAKE_BUILD_TYPE=Release \
    && cmake --build /tmp/gtest-build --parallel \
    && cmake --install /tmp/gtest-build \
    && rm -rf /tmp/gtest-build \
    && ldconfig

# PEP 668 marks the system Python as externally managed, so the agent's
# dependencies live in their own virtualenv. They are read from pyproject.toml,
# which stays the single list of dependencies.
ENV VIRTUAL_ENV=/opt/venv PATH=/opt/venv/bin:$PATH
COPY pyproject.toml /tmp/pyproject.toml
RUN python3 -m venv "$VIRTUAL_ENV" \
    && pip install --no-cache-dir --upgrade pip \
    && python -c "import tomllib; print('\n'.join(tomllib.load(open('/tmp/pyproject.toml','rb'))['project']['dependencies']))" > /tmp/requirements.txt \
    && pip install --no-cache-dir -r /tmp/requirements.txt \
    && rm /tmp/requirements.txt /tmp/pyproject.toml

# Source is bind-mounted at run time, so an image rebuild is only needed when
# dependencies or the toolchain change.
WORKDIR /app
ENV PYTHONPATH=/app
