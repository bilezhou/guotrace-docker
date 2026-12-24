ARG PYTHON_IMAGE=python:3.11-slim-trixie
FROM ${PYTHON_IMAGE} AS deps
ARG APT_MIRROR=https://deb.debian.org
ARG PYPI=https://pypi.org/simple
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 LANG=C.UTF-8 TZ=Asia/Shanghai HOME=/tmp/home
WORKDIR /app
RUN sed -i -e "s|http://deb.debian.org|$APT_MIRROR|g" /etc/apt/sources.list.d/debian.sources && \
    apt-get -o Acquire::Retries=2 update && apt-get -o Acquire::Retries=2 install -y --no-install-recommends chromium fonts-noto-cjk ca-certificates tzdata && \
    rm -rf /var/lib/apt/lists/* && \
    (test -x /usr/bin/python3 || ln -s /usr/local/bin/python /usr/bin/python3)
COPY requirements.txt .
RUN pip install --no-cache-dir --index-url "$PYPI" -r requirements.txt && pip check
RUN groupadd -g 12001 parcel && useradd -u 12001 -g parcel -M parcel && install -d -m 700 -o parcel -g parcel /data
FROM deps AS runtime
COPY --chown=12001:12001 engine ./engine
COPY --chown=12001:12001 static ./static
COPY --chown=12001:12001 bridge ./bridge
COPY --chown=12001:12001 *.py LICENSE NOTICE.md ./
USER 12001:12001
EXPOSE 8443
HEALTHCHECK --interval=60s --timeout=10s --start-period=30s CMD ["python","-c","import urllib.request,ssl;urllib.request.urlopen('https://127.0.0.1:8443/health',context=ssl._create_unverified_context(),timeout=3)"]
CMD ["python","server.py"]

# Supervisor builds the final stage. Compose selects the non-root runtime above.
FROM runtime AS supervisor
USER root
CMD ["python","-I","/app/supervisor_start.py"]
