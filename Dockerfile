# Playwright's image ships Chromium and its system libraries.
FROM mcr.microsoft.com/playwright/python:v1.65.2-noble

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
COPY docs ./docs

# Hugging Face Spaces run the container as user 1000.
RUN useradd -m -u 1000 user || true
USER 1000
ENV PORT=7860 PYTHONUNBUFFERED=1
EXPOSE 7860
CMD ["python", "-m", "app.server"]
