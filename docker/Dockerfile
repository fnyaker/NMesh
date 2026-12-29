# NMesh application image — runs a relay node with the web console (and optional
# data connector). Suitable for hosting a node on a server that opens TCP ports
# and acts as a mesh relay / rendezvous point.
#
# Takes the compiled liboqs and the installed packages from the prebuilt base
# image (docker/Dockerfile.base) into a fresh slim image, and adds the NMesh
# code, so it builds in seconds and never recompiles the crypto library. Override
# the base with --build-arg BASE_IMAGE=... (CI builds it locally when the
# published one isn't reachable).
ARG BASE_IMAGE=ghcr.io/fnyaker/nmesh-base:latest
FROM ${BASE_IMAGE} AS deps

# What runs is a fresh slim image, not the base: the base carries the compiler,
# CMake, git and the dev headers liboqs was built with, none of which a node
# needs and all of which an attacker on the box would be glad of. Only the
# built library and the installed packages are carried over.
FROM python:3.14-slim@sha256:a2b82f3c48559aa0a8446d9af49826b6e2b2016f4cd2afabfe6013ec53729170

WORKDIR /app

# The fleet app drives the system OpenSSH client to discover and provision
# machines (see Docs/Apps/fleet). Without it the provision capability reports
# itself unavailable, which is the correct behaviour but a poor default for an
# image whose whole point is managing other machines. tini is process 1: it
# hands the stop signal to the node and reaps what the apps leave behind. The
# upgrade takes the
# distribution's security fixes published since the slim image was cut.
RUN apt-get update && apt-get upgrade -y \
    && apt-get install -y --no-install-recommends openssh-client tini \
    && rm -rf /var/lib/apt/lists/*

ENV OQS_INSTALL_PATH=/opt/liboqs
COPY --from=deps /opt/liboqs /opt/liboqs
COPY --from=deps /usr/local/lib/python3.14/site-packages /usr/local/lib/python3.14/site-packages
# A running node never installs anything — its packages came from the base,
# hash-checked — so pip is not left behind, nor the copies of urllib3 and
# msgpack it carries for itself, which a scanner rightly flags and nothing
# here would ever patch.
RUN python -m pip uninstall -y pip >/dev/null \
    && python -c "import oqs; oqs.KeyEncapsulation('ML-KEM-768'); oqs.Signature('ML-DSA-65')"

# The account the node runs as. The number is fixed: a bind-mounted directory can
# be given to it from the host. /app stays root's; the node cannot write it.
RUN useradd --uid 9000 --user-group --create-home --shell /usr/sbin/nologin nmesh

COPY src/ ./src/
COPY scripts/ ./scripts/
# The fleet app pushes this tree to machines it provisions, and the bootstrap it
# sends runs `install.sh` there (which in turn runs `start.sh`) — see
# Docs/Apps/fleet. Without these the payload cannot be built at all: "no NMesh
# tree at /app".
COPY start.sh install.sh pyproject.toml requirements.txt LICENSE ./
COPY docker/entrypoint.sh /entrypoint.sh
# The bytecode now: the account cannot write it later.
RUN chmod +x /entrypoint.sh && python -m compileall -q src

# Persistent state: identity, cert store, session store, console credentials,
# and the settings (/data/nmesh.conf).
VOLUME ["/data"]

# 9000 = mesh TCP transport ; 9001/udp = mesh UDP (direct links behind NAT) ;
# 8787 = web console.
EXPOSE 9000 9001/udp 8787

# No USER: the entrypoint starts as root to hand an existing volume over, then
# becomes `nmesh` before the node starts. `user: "9000:9000"` skips that.
ENTRYPOINT ["tini", "--", "/entrypoint.sh"]
