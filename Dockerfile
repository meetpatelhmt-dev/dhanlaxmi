# Dhanlaxmi V60 cloud image. Standard library only. One worker.
# SQLite data and secrets stay outside the image.

FROM python:3.14-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/opt/dhanlaxmi/app \
    DHANLAXMI_DATA=/data \
    DHANLAXMI_HOST=0.0.0.0 \
    DHANLAXMI_APP_PORT=18845

RUN groupadd --system --gid 10001 dhanlaxmi \
    && useradd --system --uid 10001 --gid dhanlaxmi --home-dir /opt/dhanlaxmi --shell /usr/sbin/nologin dhanlaxmi \
    && mkdir -p /data /opt/dhanlaxmi/app \
    && chown -R dhanlaxmi:dhanlaxmi /data /opt/dhanlaxmi

WORKDIR /opt/dhanlaxmi/app

COPY --chown=dhanlaxmi:dhanlaxmi app/ ./

# Never ship local sample stores, credentials, or caches.
RUN rm -rf ./data ./__pycache__ ./*.sqlite3 ./*FIRST_RUN* \
    && find . -type d -name '__pycache__' -prune -exec rm -rf {} + \
    && test -f ./cloud_start.py \
    && test -f ./static/index.html \
    && test ! -e ./data/review.sqlite3

USER dhanlaxmi

VOLUME ["/data"]
EXPOSE 18845

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -B -c "import os,urllib.request; port=os.environ.get('DHANLAXMI_APP_PORT','18845'); req=urllib.request.Request('http://127.0.0.1:%s/api/health'%port, headers={'Host':'dhanlaxmi.sellerstrustnetwork.com'}); urllib.request.urlopen(req, timeout=4)"

CMD ["python", "-B", "cloud_start.py"]
