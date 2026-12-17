# Buildin → Markdown — production-образ для Layero (runtime: docker)
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONIOENCODING=utf-8 \
    HOST=0.0.0.0 \
    PORT=8080 \
    DATA_DIR=/home/app/data

WORKDIR /app

# Непривилегированный пользователь и каталог для временных задач.
# На Layero диск контейнера временный: файлы живут до перезапуска/засыпания.
RUN groupadd --gid 10001 app \
    && useradd --uid 10001 --gid app --create-home --home-dir /home/app --shell /usr/sbin/nologin app \
    && mkdir -p /home/app/data \
    && chown -R app:app /home/app

COPY --chown=app:app buildin_export ./buildin_export

USER app
EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=4s --start-period=15s --retries=3 \
    CMD python -c "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:' + os.environ.get('PORT', '8080') + '/api/health', timeout=3).read()"

# CLI читает HOST, PORT и DATA_DIR из окружения; платформа передаёт свой PORT.
CMD ["sh", "-c", "exec python -m buildin_export serve --host 0.0.0.0 --port \"${PORT:-8080}\" --data-dir \"${DATA_DIR:-/home/app/data}\" --no-browser"]