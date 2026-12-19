# Grafana for Render (public web service, login required). Build context: infra/observability
FROM grafana/grafana:11.3.1
COPY render/grafana/datasources.yaml /etc/grafana/provisioning/datasources/ds.yaml
COPY grafana/dashboards.yaml /etc/grafana/provisioning/dashboards/db.yaml
COPY grafana/travel-planner.json /var/lib/grafana/dashboards/travel-planner.json
ENV GF_AUTH_ANONYMOUS_ENABLED=false \
    GF_USERS_ALLOW_SIGN_UP=false \
    GF_SECURITY_COOKIE_SECURE=true \
    GF_ANALYTICS_REPORTING_ENABLED=false
USER 472
