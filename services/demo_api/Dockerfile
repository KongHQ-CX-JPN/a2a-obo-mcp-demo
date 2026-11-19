# ビルドコンテキストは services/ (標準ライブラリだけ)
FROM python:3.12-slim
WORKDIR /app
COPY demo_api/server.py .
ENV PORT=8080
EXPOSE 8080
USER nobody
CMD ["python", "-u", "server.py"]
