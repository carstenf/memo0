FROM python:3.12.12-slim-bookworm
ENV PYTHONUNBUFFERED=1 PIP_ROOT_USER_ACTION=ignore
COPY requirements.txt /
RUN pip install --no-cache-dir --no-deps --retries 10 --timeout 60 \
    --extra-index-url https://download.pytorch.org/whl/cpu -r /requirements.txt
# bge-m3 (multilingual, 1024 dims) baked in at a pinned revision; nothing is downloaded at runtime
RUN python -c "from huggingface_hub import snapshot_download; snapshot_download('BAAI/bge-m3', \
    revision='5617a9f61b028005a4858fdac845db406aefb181', local_dir='/model', \
    allow_patterns=['*.json', 'pytorch_model.bin', 'sentencepiece.bpe.model'], ignore_patterns=['onnx/*'])"
ENV HF_HUB_OFFLINE=1
COPY embed.py /
CMD ["python", "/embed.py"]
