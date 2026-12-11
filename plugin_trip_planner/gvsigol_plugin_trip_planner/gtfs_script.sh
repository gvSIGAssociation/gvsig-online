#!/bin/bash
#
# Genera el grafo de OTP si se ejecuta en el nodo indicado y programa el reinicio de OTP.
# $1 host que debe crear el grafo, o "any" para generarlo en el nodo donde se ejecute
#    (con varios nodos y un único worker de Celery que recoge la tarea, cae en cualquiera)
# $2 service del systemd a reiniciar
# $3 directorio base donde buscar gtfs ($3/GTFS) y crear grafo ($3/graphs/$5); logs en $3/logs
# $4 jar de otp
# $5 router OTP
# $6 delay para reiniciar servicios (formato de sleep: 30m, 10s...), o "watch" para no
#    reiniciar desde aquí: lo hace en cada nodo el vigilante del plugin (OTP_WATCH_ROUTERS)
# $7 directorio lucene
#
# Variables de entorno:
#   OTP_BUILD_XMX  heap máximo de java para generar el grafo (por defecto 4G). El plugin
#                  la pasa desde su setting OTP_BUILD_XMX.
#
# Sale con código distinto de 0 si algo falla, para que el plugin lo muestre como error.

if [ -z "$1" ]; then
    echo "ERROR: gtfs_script.sh host not defined"
    exit 1
fi
if [ -z "$2" ]; then
    echo "ERROR: gtfs_script.sh systemd OTP service not defined"
    exit 1
fi
if [ -z "$3" ]; then
    echo "ERROR: gtfs_script.sh base directory not defined"
    exit 1
fi
if [ -z "$4" ]; then
    echo "ERROR: gtfs_script.sh OTP jar path not defined"
    exit 1
fi
if [ -z "$5" ]; then
    echo "ERROR: gtfs_script.sh OTP router not defined"
    exit 1
fi
if [ -z "$6" ]; then
    echo "ERROR: gtfs_script.sh delay to restart OTP not defined"
    exit 1
fi
if [ -z "$7" ]; then
    echo "ERROR: gtfs_script.sh lucene directory not defined"
    exit 1
fi

HOST=$1
SERVICE=$2
BASE=$3
JAR=$4
ROUTER=$5
DELAY=$6
LUCENE=$7
BUILD_XMX=${OTP_BUILD_XMX:-4G}
GRAPH_DIR="$BASE/graphs/$ROUTER"
LOG_DIR="$BASE/logs"

mkdir -p "$LOG_DIR" || exit 1

if [ "$HOST" != "any" ] && [ "$HOSTNAME" != "$HOST" ]; then
    echo "WARNING: No se va a regenerar el grafo porque $HOSTNAME es distinto a $HOST"
else
    if ! ls "$BASE"/GTFS/*.zip >/dev/null 2>&1; then
        echo "ERROR: no hay ficheros GTFS en $BASE/GTFS"
        exit 1
    fi
    if ! command -v java >/dev/null 2>&1; then
        echo "ERROR: java no está instalado en $HOSTNAME"
        exit 1
    fi
    if [ ! -f "$JAR" ]; then
        echo "ERROR: no se encuentra el jar de OTP en $HOSTNAME: $JAR"
        exit 1
    fi
    mkdir -p "$GRAPH_DIR" || exit 1

    # Un solo build a la vez entre todos los nodos (el directorio está en NFS)
    exec 9>"$BASE/graphs/.build.lock" || exit 1
    if command -v flock >/dev/null 2>&1; then
        flock -w 1800 9 || { echo "ERROR: otro nodo está generando el grafo"; exit 1; }
    fi

    # Se genera en un directorio aparte y el Graph.obj se sustituye con un rename atómico,
    # para que ningún OTP que arranque durante el build lea un grafo a medias.
    BUILD_DIR="$BASE/graphs/.build-$ROUTER"
    rm -rf "$BUILD_DIR"
    mkdir -p "$BUILD_DIR" || exit 1
    cp "$BASE"/GTFS/*.zip "$BUILD_DIR"/ || exit 1
    # Resto de entradas del router (OSM .pbf, build-config.json...) por enlace simbólico
    for f in "$GRAPH_DIR"/*; do
        [ -f "$f" ] || continue
        case "$(basename "$f")" in
            Graph.obj|Graph.obj.*|*.zip) ;;
            *) ln -s "$f" "$BUILD_DIR/" || exit 1 ;;
        esac
    done

    echo "INFO: START OTP graph process ($ROUTER) on $HOSTNAME $(date) (-Xmx$BUILD_XMX)"
    java -Xmx"$BUILD_XMX" -jar "$JAR" --build "$BUILD_DIR"
    RC=$?
    if [ $RC -ne 0 ] || [ ! -s "$BUILD_DIR/Graph.obj" ]; then
        echo "ERROR: la generación del grafo ha fallado en $HOSTNAME (código $RC)"
        rm -rf "$BUILD_DIR"
        exit $(( RC == 0 ? 1 : RC ))
    fi
    mv -f "$BUILD_DIR/Graph.obj" "$GRAPH_DIR/Graph.obj" || exit 1
    rm -f "$GRAPH_DIR"/*.zip
    mv "$BUILD_DIR"/*.zip "$GRAPH_DIR"/
    rm -rf "$BUILD_DIR"
    echo "INFO: STOP OTP graph process ($ROUTER) on $HOSTNAME $(date)"
    # Se suelta el cerrojo ya: si no, lo heredaría el reinicio diferido (nohup + sleep)
    # y el siguiente router esperaría a que acabase ese sleep
    exec 9>&-
fi

# Reinicio diferido de OTP (borrando el índice lucene). Se desacopla por completo
# (nohup + salida a fichero) para que quien lanza el script no espere al sleep.
if [ "$DELAY" = "watch" ]; then
    echo "INFO: el reinicio de OTP ($SERVICE) lo hará el vigilante de cada nodo"
elif command -v sudo >/dev/null 2>&1 && command -v systemctl >/dev/null 2>&1; then
    echo "INFO: Lanzando reinicio de OTP ($SERVICE) para dentro de $DELAY"
    nohup bash -c "sleep $DELAY && sudo systemctl stop $SERVICE; rm -rf $LUCENE; sudo systemctl start $SERVICE; sudo systemctl status $SERVICE" \
        > "$LOG_DIR/$HOSTNAME-otp_status.log" 2>&1 < /dev/null &
else
    echo "WARNING: sudo/systemctl no disponibles en $HOSTNAME; reinicia OTP ($SERVICE) manualmente"
fi
exit 0
