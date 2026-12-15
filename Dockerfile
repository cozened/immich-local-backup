# SPDX-License-Identifier: AGPL-3.0-only
FROM golang:1.26@sha256:dd1390438221f8eeb6ac8d2c298a22a55a7212a09d2e66bee100f6103e036d62 AS engine
ARG ARCHIVER_COMMIT=05d0522d0bf35a2440d624a9735df8edfb4e8a5f
WORKDIR /src
RUN git init && git remote add origin https://github.com/pixelunioneu/immich-archiver.git \
    && git fetch --depth 1 origin ${ARCHIVER_COMMIT} && git checkout --detach FETCH_HEAD \
    && test "$(git rev-parse HEAD)" = "${ARCHIVER_COMMIT}"
COPY engine/hardening.patch /tmp/hardening.patch
COPY engine/hardening_test.go /src/internal/archive/ilb_hardening_test.go
RUN git apply --check /tmp/hardening.patch && git apply /tmp/hardening.patch \
    && go test ./... \
    && CGO_ENABLED=0 go build -trimpath -ldflags='-s -w -X github.com/pixelunioneu/immich-archiver/cmd.version=ilb-05d0522-patched' -o /out/immich-archiver . \
    && rm -rf .git

# Curated build inputs only: never include runtime config, keys, media or research notes.
FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7 AS source
WORKDIR /source/immich-local-backup
COPY LICENSE NOTICE.md README.md Dockerfile compose.yaml .dockerignore .gitignore ./
COPY ilb ./ilb
COPY packaging ./packaging
COPY engine ./engine
COPY tests ./tests
COPY docs ./docs
COPY .github ./.github
COPY --from=engine /src ./upstream/immich-archiver
RUN python -c 'import tarfile; t=tarfile.open("/source.tar.gz", "w:gz"); t.add(".", arcname="immich-local-backup", filter=lambda i: None if "__pycache__" in i.name or i.name.endswith(".pyc") else i); t.close()'

FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7
ARG APP_VERSION=0.1.0-dev
ARG SOURCE_URL=
LABEL org.opencontainers.image.title="Immich Local Backup" \
      org.opencontainers.image.description="Scheduled and verified local archives of remote Immich originals" \
      org.opencontainers.image.version="${APP_VERSION}" \
      org.opencontainers.image.source="${SOURCE_URL}" \
      org.opencontainers.image.licenses="AGPL-3.0-only"
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 ILB_APP_VERSION=${APP_VERSION}
WORKDIR /app
COPY --from=engine /out/immich-archiver /usr/local/bin/immich-archiver
# Corresponding engine source, exact patch and license accompany this private build.
COPY --from=engine /src /usr/share/immich-archiver-source
COPY engine/hardening.patch /usr/share/immich-archiver-source/ILB-hardening.patch
COPY ilb /app/ilb
COPY LICENSE NOTICE.md /usr/share/immich-local-backup/
COPY --from=source /source.tar.gz /usr/share/immich-local-backup/source.tar.gz
USER 0:0
EXPOSE 8080
HEALTHCHECK --interval=60s --timeout=5s CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=3).close()"]
ENTRYPOINT ["python", "-m", "ilb.entrypoint"]
CMD ["serve"]
