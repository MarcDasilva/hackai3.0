"""The matcher model, loaded ONCE and kept warm: graph.py spawns a fresh process per run and loading
the model there cost fifty seconds every time. Stdlib HTTP, one endpoint.

    .venv/bin/python embed_server.py 41236          # then EMBED_URL=http://127.0.0.1:41236/embed
    POST /embed {"texts": [...]} -> {"vectors": [[...], ...]}   (normalised, cosine = dot)
"""
import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from sentence_transformers import SentenceTransformer

MODEL = "helperfci/researcher-matcher-bge-base-v5"
model = SentenceTransformer(MODEL)
print("loaded", MODEL, "dim", model.get_sentence_embedding_dimension(), flush=True)


class H(BaseHTTPRequestHandler):
    def do_POST(self):
        texts = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["texts"]
        vecs = model.encode(texts, normalize_embeddings=True, batch_size=64).tolist()
        body = json.dumps({"vectors": vecs}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        pass


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 41236
    print("embed server on", port, flush=True)
    ThreadingHTTPServer(("127.0.0.1", port), H).serve_forever()
