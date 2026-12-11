#!/bin/bash
#
# Reinicia un OTP gestionado por systemd borrando antes su índice lucene.
# Lo lanza el vigilante del plugin (OTP_RESTART_SCRIPT) en cada nodo cuando cambia el grafo.
# $1 service de systemd
# $2 directorio lucene (opcional)

SERVICE=$1
LUCENE=$2
if [ -z "$SERVICE" ]; then
    echo "ERROR: otp_restart.sh systemd OTP service not defined"
    exit 1
fi

echo "INFO: reiniciando $SERVICE en $HOSTNAME $(date)"
sudo -n systemctl stop "$SERVICE" || { echo "ERROR: no se puede parar $SERVICE (¿permiso sudo?)"; exit 1; }
if [ -n "$LUCENE" ]; then
    rm -rf "$LUCENE"
fi
sudo -n systemctl start "$SERVICE" || { echo "ERROR: no se puede arrancar $SERVICE"; exit 1; }
sleep 5
if systemctl is-active --quiet "$SERVICE"; then
    echo "INFO: $SERVICE activo"
else
    echo "ERROR: $SERVICE no está activo tras el reinicio"
    systemctl status "$SERVICE" --no-pager 2>&1 | tail -n 20
    exit 1
fi
