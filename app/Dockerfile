FROM bluenviron/mediamtx:1.23.0@sha256:f4834aaaae8fc4ddd120c19e2355d970a3d261202a9050c4fa69e56c55ef8b4a AS mtx

FROM python:3.14-alpine@sha256:9d944bbbe74e157fd2489f44c5217fdf29c5edde90a11f1a99626570ae0ce193
# 先把系統套件升到最新：底下那一層的映像不一定跟得上安全性更新。真正放上去的是做好、測過、釘住的那一份
RUN apk upgrade --no-cache && apk add --no-cache age
COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir --no-deps --only-binary=:all: --require-hashes -r /tmp/requirements.txt && rm /tmp/requirements.txt
# 換設定檔之前，用同一版的 MediaMTX 檢查：寫壞的設定檔一換上去，它會直接結束，全部人斷線
COPY --from=mtx /mediamtx /usr/local/bin/mediamtx
WORKDIR /srv
COPY relay relay
COPY web web
RUN python -m compileall -q relay && chmod -R a+rX /srv
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
USER 10001:10001
CMD ["python", "-m", "relay", "serve"]
