#!/bin/sh
# Renders the scrape config from environment variables, then starts Prometheus.
#   APP_HOSTPORT   host:port of the travel-planner web service on Render's private network (render.yaml: fromService hostport)
#   METRICS_TOKEN  same value as the app's METRICS_TOKEN (render.yaml: shared env var group)
set -eu
: "${APP_HOSTPORT:?APP_HOSTPORT is required}"
: "${METRICS_TOKEN:?METRICS_TOKEN is required}"
umask 077
printf '%s' "$METRICS_TOKEN" > /tmp/metrics_token       # never printed, never written into the image
sed "s|__APP_HOSTPORT__|${APP_HOSTPORT}|g" /etc/prometheus/prometheus.yml.tmpl > /tmp/prometheus.yml
exec /bin/prometheus \
  --config.file=/tmp/prometheus.yml \
  --storage.tsdb.path=/prometheus \
  --storage.tsdb.retention.time=15d \
  --web.listen-address=0.0.0.0:9090
