# PostgreSQL 16.15 + pgvector 0.8.7 base pinned by the local Registry digest.
FROM pgvector/pgvector:pg16@sha256:0dd3149a06e4579a0d70d8fef9945636cd514005e7237deb27f9b67886f8dc4f

ARG LIBSODIUM_VERSION=1.0.22
ARG LIBSODIUM_SHA256=adbdd8f16149e81ac6078a03aca6fc03b592b89ef7b5ed83841c086191be3349
ARG PGSODIUM_VERSION=3.1.11
ARG PGSODIUM_SHA256=c8fef093d6d3afe859b03abcf7f598e9fce4298f7bfff283434bc300cba203ab

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
    build-essential=12.9 ca-certificates=20250419~deb12u2 curl=7.88.1-10+deb12u15 \
    pkg-config=1.8.1-1 postgresql-server-dev-16=16.15-1.pgdg12+2 unzip=6.0-28+deb12u1 \
 && rm -rf /var/lib/apt/lists/* \
 && mkdir -p /tmp/compat-src \
 && curl --fail --location --silent --show-error "https://download.libsodium.org/libsodium/releases/libsodium-${LIBSODIUM_VERSION}.tar.gz" -o /tmp/compat-src/libsodium.tar.gz \
 && echo "${LIBSODIUM_SHA256}  /tmp/compat-src/libsodium.tar.gz" | sha256sum --check - \
 && tar -xzf /tmp/compat-src/libsodium.tar.gz -C /tmp/compat-src \
 && cd "/tmp/compat-src/libsodium-${LIBSODIUM_VERSION}" \
 && ./configure --prefix=/usr/local --disable-static \
 && make -j"$(nproc)" \
 && make install \
 && ldconfig \
 && curl --fail --location --silent --show-error "https://api.pgxn.org/dist/pgsodium/${PGSODIUM_VERSION}/pgsodium-${PGSODIUM_VERSION}.zip" -o /tmp/compat-src/pgsodium.zip \
 && echo "${PGSODIUM_SHA256}  /tmp/compat-src/pgsodium.zip" | sha256sum --check - \
 && unzip -q /tmp/compat-src/pgsodium.zip -d /tmp/compat-src \
 && cd "/tmp/compat-src/pgsodium-${PGSODIUM_VERSION}" \
 && make \
 && make install \
 && test -f "$(pg_config --sharedir)/extension/pgsodium.control" \
 && test -f "$(pg_config --pkglibdir)/pgsodium.so" \
 && ldd "$(pg_config --pkglibdir)/pgsodium.so" \
 && ! ldd "$(pg_config --pkglibdir)/pgsodium.so" | grep -q 'not found' \
 && rm -rf /tmp/compat-src

RUN libsodium_version="$(pkg-config --modversion libsodium)" \
 && test "$libsodium_version" = "${LIBSODIUM_VERSION}" \
 && printf 'libsodium=%s\\n' "$libsodium_version" \
 && pg_config --version \
 && grep "default_version" "$(pg_config --sharedir)/extension/vector.control" \
 && dpkg-query -W -f='${binary:Package}=${Version}\\n' build-essential ca-certificates curl pkg-config postgresql-server-dev-16 unzip

