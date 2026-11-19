# ビルドコンテキストは services/ (共通コード demo_common を含める)
FROM python:3.12-slim
WORKDIR /app
COPY notify_relay/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY demo_common ./demo_common
COPY notify_relay ./notify_relay
# トレースは、OTel Collector へ送る (宛先は OTEL_EXPORTER_OTLP_ENDPOINT、サービス名は OTEL_SERVICE_NAME。compose で指定する)。
# OTEL_PROPAGATORS を tracecontext に絞る: 既定の baggage を含めると、呼び出し元が付けた baggage ヘッダーが、そのまま次へ転送される。
# a2a-sdk の計装は、内部メソッド全部に SERVER スパンを付けて、疑似リクエストで埋めるので止める
ENV OTEL_TRACES_EXPORTER=otlp OTEL_METRICS_EXPORTER=none OTEL_LOGS_EXPORTER=none \
    OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf OTEL_PROPAGATORS=tracecontext OTEL_INSTRUMENTATION_A2A_SDK_ENABLED=false
EXPOSE 8080
CMD ["opentelemetry-instrument", "uvicorn", "notify_relay.main:app", "--host", "0.0.0.0", "--port", "8080"]
