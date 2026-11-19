# edge: SPA（web/）と、Kong・notify-relay への中継（edge/default.conf）。
# ビルドコンテキストは、A2A_Catalog_demo_compose/ のルート（compose の build で context: . と dockerfile: edge/Dockerfile を指定する）。
FROM nginx:1.27-alpine
RUN rm -f /etc/nginx/conf.d/default.conf
COPY edge/default.conf /etc/nginx/conf.d/default.conf
# config.js は、起動時に、環境変数から生成する（テンプレートは、nginx の templates 機能の対象外の場所に置く）
COPY web/config.js.template /usr/share/nginx/templates-spa/config.js.template
COPY edge/40-config-js.sh /docker-entrypoint.d/40-config-js.sh
RUN chmod +x /docker-entrypoint.d/40-config-js.sh
COPY web/index.html web/app.js web/tasks.js web/styles.css /usr/share/nginx/html/
COPY web/vendor /usr/share/nginx/html/vendor
EXPOSE 8080
