# Optional pinned quality-measurement FFmpeg builder, not used by the default
# runtime. Build only after the container probe confirms the distro build
# lacks XPSNR, then mount/copy /opt/quality-ffmpeg/bin/{ffmpeg,ffprobe} and set
# AB_MONITOR_QUALITY_FFMPEG/AB_MONITOR_QUALITY_FFPROBE. A new binary changes
# recipe identity; recover the old verified binary first when v1 cache reuse
# is required.
FROM python:3.12-slim
ARG FFMPEG_VERSION=7.1.5
ARG FFMPEG_SHA256=de668509caf9e35e3cd162473441fdb29538c6d96ed080292b3cf9e6fc5d558f
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential ca-certificates curl xz-utils pkg-config nasm libx264-dev \
    && rm -rf /var/lib/apt/lists/*
RUN curl -fsSL "https://ffmpeg.org/releases/ffmpeg-${FFMPEG_VERSION}.tar.xz" -o /tmp/ffmpeg.tar.xz \
    && echo "${FFMPEG_SHA256}  /tmp/ffmpeg.tar.xz" | sha256sum -c - \
    && mkdir -p /src && tar -xf /tmp/ffmpeg.tar.xz -C /src --strip-components=1 \
    && cd /src && ./configure --prefix=/opt/quality-ffmpeg --disable-doc --disable-debug \
       --disable-autodetect --disable-network --enable-gpl --enable-libx264 \
       --enable-static --disable-shared \
    && make -j"$(nproc)" \
    && make install \
    && strip /opt/quality-ffmpeg/bin/ffmpeg /opt/quality-ffmpeg/bin/ffprobe
