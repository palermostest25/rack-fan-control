# pinned by digest for reproducible builds; Dependabot proposes the updates
FROM python:3.15-alpine@sha256:0f9552bb28711333da16915ec146f5e6bb44a7fdac9ced15dc17c2e0206346dd

# ipmitool: Dell, Supermicro and generic IPMI. openssh-client + sshpass: HPE iLO 4 with unlocked firmware.
# openssl: makes the page's own certificate when TLS=auto.
# tzdata: quiet hours follow the TZ variable.
# pip and setuptools only install packages, and Fan Control installs none: they go, with the libraries
# they bundle (urllib3, msgpack...) and whatever vulnerabilities those carry.
# apk upgrade: Alpine fixes a library (musl, zlib...) days before the pinned base image is rebuilt and
# Dependabot moves the digest; every build takes those fixes instead of shipping a known hole meanwhile.
RUN python -m pip uninstall -y pip setuptools wheel; \
    rm -rf /usr/local/lib/python3*/ensurepip /root/.cache; \
    apk upgrade --no-cache \
 && apk add --no-cache ipmitool openssh-client openssl sshpass tzdata \
 && adduser -D -H -u 1000 app \
 && mkdir /data && chown app:app /data

WORKDIR /app
COPY app.py ./
COPY fanctl ./fanctl
COPY web ./web
COPY scripts/askpass.sh ./scripts/
# docker exec -it fan-control rack-fan-control status
RUN printf '#!/bin/sh\nexec python /app/fanctl/cli.py "$@"\n' > /usr/local/bin/rack-fan-control && chmod 755 /usr/local/bin/rack-fan-control

ARG VERSION=dev
ENV APP_VERSION=$VERSION DATA_DIR=/data CONTROL_SOCKET=/data/control.sock PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
USER app
VOLUME /data
EXPOSE 8080
# liveness, not BMC health: a BMC that stops answering must not get the container restarted
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s CMD wget -qO- "http://127.0.0.1:${PORT:-8080}/livez" || exit 1
# exec form: python is PID 1 and receives SIGTERM, so fans go back to automatic on `docker stop`
CMD ["python", "app.py"]
