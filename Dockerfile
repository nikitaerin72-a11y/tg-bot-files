FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
COPY bot.py storage.py telegram.py ./
COPY assets/ ./assets/
CMD ["python", "bot.py"]
