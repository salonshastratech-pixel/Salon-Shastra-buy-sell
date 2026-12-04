# TeamOS web app image for Cloudflare Containers (built by Workers Builds from cloudflare/wrangler.jsonc).
# Same start command as Render, on port 8080. The database stays on Supabase (DATABASE_URL).
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PORT=8080
WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY teamos ./teamos
COPY migrations ./migrations
COPY wsgi.py ./

EXPOSE 8080
# 2 workers × 4 threads, like Render; 90 s timeout for slow sheet reads
CMD ["sh", "-c", "exec gunicorn wsgi:app --bind 0.0.0.0:${PORT} --workers 2 --threads 4 --timeout 90 --forwarded-allow-ips='*'"]
