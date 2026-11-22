"""memo0 embed: local BGE-M3 dense embeddings (CPU) for document search. Holds no data.

POST /embed {"texts": [...]} -> {"vectors": [[...]]} (L2-normalized, 1024 dims); stack network only.
"""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import torch
from sentence_transformers import SentenceTransformer

torch.set_num_threads(4)
MODEL = SentenceTransformer("/model", device="cpu")
MODEL.max_seq_length = 1024
LOCK = threading.Lock()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def reply(self, code, obj):
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        try:
            texts = [str(t)[:8000] for t in json.loads(self.rfile.read(int(self.headers["content-length"])))["texts"]]
        except (ValueError, KeyError, TypeError):
            return self.reply(400, {"error": "bad request"})
        with LOCK:
            vecs = MODEL.encode(texts, batch_size=8, normalize_embeddings=True, convert_to_numpy=True)
        self.reply(200, {"vectors": vecs.astype("float32").tolist()})


ThreadingHTTPServer(("0.0.0.0", 8000), Handler).serve_forever()
