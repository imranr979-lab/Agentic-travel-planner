# Prometheus for Render (private service). Build context: infra/observability  (see render.yaml, dockerContext)
FROM prom/prometheus:v2.55.1
COPY render/prometheus/prometheus.yml.tmpl /etc/prometheus/prometheus.yml.tmpl
COPY render/prometheus/entrypoint.sh /entrypoint.sh
COPY alert-rules.yaml /etc/prometheus/alert-rules.yaml
USER root
RUN chmod +x /entrypoint.sh && mkdir -p /prometheus && chown -R nobody:nobody /prometheus
USER nobody
ENTRYPOINT ["/bin/sh", "/entrypoint.sh"]
