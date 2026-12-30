FROM python:3.15-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PROMPTSIM_HOST=0.0.0.0 \
    PROMPTSIM_PORT=8000 \
    PROMPTSIM_CONTENT_DIR=/app/dialogs

WORKDIR /app

COPY pyproject.toml README.md ./
COPY promptsim ./promptsim
COPY dialogs ./dialogs

RUN pip install --no-cache-dir .

EXPOSE 8000

CMD ["python", "-m", "promptsim"]
