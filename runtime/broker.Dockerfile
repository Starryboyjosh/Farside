FROM python:3.13-slim-trixie@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7 AS broker

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
ARG FARSIDE_BROKER_UID=10001
WORKDIR /srv/farside
RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid "${FARSIDE_BROKER_UID}" farside \
    && useradd --uid "${FARSIDE_BROKER_UID}" --gid "${FARSIDE_BROKER_UID}" --no-create-home --shell /usr/sbin/nologin farside \
    && mkdir -p /data /run/farside \
    && chown "${FARSIDE_BROKER_UID}:${FARSIDE_BROKER_UID}" /data /run/farside \
    && python3 -m pip uninstall -y pip \
    && rm -rf /usr/local/lib/python3.13/ensurepip
COPY runtime/broker.py ./broker.py
COPY runtime/probe_contract.py ./probe_contract.py
USER ${FARSIDE_BROKER_UID}:${FARSIDE_BROKER_UID}
EXPOSE 8001
CMD ["python3", "/srv/farside/broker.py"]
