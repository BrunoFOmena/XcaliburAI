# ECHOLAS pipeline image (issue #4): every tool the five modules run, at the versions
# locked in ../src/xcalibur_echolas/workflow/envs/*.linux-64.lock.
#
# Build from packages/xcalibur-echolas (see README):
#   docker build -f docker/Dockerfile -t ghcr.io/brunofomena/xcalibur-echolas:<version> .
#
# Written for XcaliburAI from the tools the modules use; ECHOLAS (MIT,
# https://github.com/MCamposDA/ECHOLAS) has its own Docker files, which were not copied.

# The base is pinned by digest (the tag's multi-architecture index), so a tag published
# again cannot change the image without a change here (#71). To move to another base,
# read its digest with `docker buildx imagetools inspect mambaorg/micromamba:<tag>`.
FROM mambaorg/micromamba:2.0.5-debian12-slim@sha256:8d0d4cad074afe3ac93b58dce88bd2659153d3fa6de3a6968f501710e8d3c832

ENV ECHOLAS_HOME=/opt/echolas
COPY --chown=$MAMBA_USER:$MAMBA_USER src/xcalibur_echolas/workflow/envs/ ${ECHOLAS_HOME}/envs/

# Explicit locks: the same packages, builds and checksums on every build.
RUN micromamba create -y -n echolas -f ${ECHOLAS_HOME}/envs/echolas.linux-64.lock \
 && micromamba create -y -n echolas-pca -f ${ECHOLAS_HOME}/envs/echolas-pca.linux-64.lock \
 && micromamba clean --all --yes

# The main environment is on PATH. The PCA step (RUN_PCA) gets echolas-pca in front of it
# from the docker profile of nextflow.config (containerOptions), because GATK's package
# brings its own older R. PATH is written out in full so that the profile can repeat it;
# tests/test_echolas_container.py checks the two agree.
# Nextflow runs tasks as the calling user (docker profile), who may have no home here.
ENV PATH=/opt/conda/envs/echolas/bin:/opt/conda/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin \
    HOME=/tmp \
    LC_ALL=C.UTF-8

COPY --chown=$MAMBA_USER:$MAMBA_USER docker/check-tools.sh ${ECHOLAS_HOME}/check-tools.sh
# Fails the build if any tool is missing or at another version; keeps the list in the image.
RUN bash ${ECHOLAS_HOME}/check-tools.sh ${ECHOLAS_HOME}/envs > ${ECHOLAS_HOME}/tool-versions.tsv \
 && cat ${ECHOLAS_HOME}/tool-versions.tsv

# Labels last, so that changing them does not rebuild the environments. The run record
# reads the tool list from the file org.xcalibur.tool-versions names (issue #70). The
# release workflow passes the version and the commit (.github/workflows/release-image.yml);
# `source` links the package on ghcr.io to the repository.
ARG VERSION=0.0.0
ARG REVISION=unknown
LABEL org.opencontainers.image.title="xcalibur-echolas" \
      org.opencontainers.image.description="Tools of the ECHOLAS pipeline (XcaliburAI)" \
      org.opencontainers.image.source="https://github.com/BrunoFOmena/XcaliburAI" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${REVISION}" \
      org.opencontainers.image.licenses="AGPL-3.0-or-later AND MIT" \
      org.xcalibur.tool-versions="/opt/echolas/tool-versions.tsv"
