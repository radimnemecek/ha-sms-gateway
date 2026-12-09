ARG BUILD_FROM
FROM $BUILD_FROM

# Python a dvě knihovny: sériový port (modem) a MQTT.
# Verze jsou pevně dané, aby se doplněk sestavil pokaždé stejně.
RUN apk add --no-cache python3 py3-pip \
    && pip3 install --no-cache-dir --break-system-packages pyserial==3.5 paho-mqtt==2.1.0

WORKDIR /app
COPY gsm.py gsm_io.py ha_entities.py sms_manager.py LICENSE ./

ARG BUILD_VERSION
ENV BUILD_VERSION=${BUILD_VERSION}

# with-contenv předá procesu proměnné prostředí z HA (např. časové pásmo pro logy)
CMD ["/command/with-contenv", "python3", "-u", "/app/sms_manager.py"]
