FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends tzdata && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY update.py actor_name_fix.py actor_name_overrides.json ./
CMD ["python", "-u", "update.py"]
