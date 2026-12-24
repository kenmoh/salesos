# StoreFlow VM Deployment

Architecture:

- FastAPI Cloud: web app only (HTTP)
- Oracle VM (1 GB, IP `130.162.165.234`, user `ubuntu`): Celery worker, beat, outbox relay, event consumer
- CloudAMQP: RabbitMQ broker (existing)
- Cloud Redis (Layerbase): Celery result backend + cache (existing)
- Neon: Postgres (existing)

## Repo on the VM

```
/opt/storeflow   (venv: /opt/storeflow/.venv, env: /opt/storeflow/.env)
```

SSH (from Windows):

```
ssh -i "C:/Users/kenne/Downloads/ssh-key-2026-11-03.key" ubuntu@130.162.165.234
```

## Deploy / update steps

Apply database migrations before deploying application code that depends on them:

```
uv run alembic upgrade head
```

For example, the sales API requires the `cart_id` migration before the latest
sales model can be used.

```
cd /opt/storeflow
git pull
uv sync --frozen
uv run alembic upgrade head
sudo cp deploy/*.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now celery-worker outbox-relay event-consumer celery-beat
```

One-shot alternative after a fresh clone:

```
sudo bash deploy/deploy_vm.sh
```

## Product import templates

After applying migrations to a database for the first time, upload and register
the shared CSV and XLSX templates from the repository root:

```
uv run python -m scripts.upload_product_import_templates
```

Run this again whenever the generated templates change. It uploads the public
Cloudinary assets and upserts their secure URLs into the database selected by
`DATABASE_URL`. Set `CLOUDINARY_CLOUD_NAME`, `CLOUDINARY_API_KEY`, and
`CLOUDINARY_SECRET` in the environment used for the command. The script is
safe to rerun; the API reports templates as unavailable until both formats are
registered.

## .env notes

- `CELERY_RESULT_BACKEND` must end with `?ssl_cert_reqs=CERT_NONE`
  (redis-py refuses a bare `rediss://` URL — see the MITM warning in beat logs).
- `RABBIT_MQ_URL` doubles as the Celery broker via alias `celery_broker_url`.

## Watching logs

On the VM:

```
bash deploy/watch.sh                  # status of all services + last lines
bash deploy/watch.sh event-consumer   # follow one service
```

From Windows:

```
ssh -i "C:/Users/kenne/Downloads/ssh-key-2026-11-03.key" ubuntu@130.162.165.234 "cd /opt/storeflow && bash deploy/watch.sh"
ssh -i "C:/Users/kenne/Downloads/ssh-key-2026-11-03.key" ubuntu@130.162.165.234 "sudo journalctl -u event-consumer -f"
```

Monitor memory with `free -m` (952 MB RAM + 2 GB swap; expect ~500 MB used).
