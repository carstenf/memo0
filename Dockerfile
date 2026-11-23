FROM python:3.12.12-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends git tesseract-ocr tesseract-ocr-deu tesseract-ocr-eng \
    && rm -rf /var/lib/apt/lists/* && git config --system safe.directory '*'  # vault files belong to uid 999
ENV TESSDATA_PREFIX=/usr/share/tesseract-ocr/5/tessdata PYTHONUNBUFFERED=1 PIP_ROOT_USER_ACTION=ignore
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir --no-deps --retries 10 --timeout 60 -r requirements.txt
RUN pip install --no-cache-dir --retries 10 --timeout 60 setuptools==84.2.1  # builds memo0 below; pinned, cached layer
COPY pyproject.toml .
COPY memo0 memo0
RUN pip install --no-cache-dir --no-deps --no-build-isolation .  # no PyPI fetch at each code change
CMD ["memo0"]
