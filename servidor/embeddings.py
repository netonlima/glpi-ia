"""Geração de vetores (embeddings) pelo Ollama local."""
import numpy as np
import requests


class Embedder:
    def __init__(self, cfg):
        o = cfg["ollama"]
        self.base = o.get("url", "http://127.0.0.1:11434").rstrip("/")
        self.modelo = o.get("modelo_embeddings", "bge-m3")
        self.usar_gpu = o.getboolean("usar_gpu", False)
        self.manter = o.get("manter_carregado", "30m")

    def gerar(self, textos: list[str]) -> np.ndarray:
        payload = {"model": self.modelo, "input": textos, "keep_alive": self.manter, "truncate": True}
        if not self.usar_gpu:
            payload["options"] = {"num_gpu": 0}  # roda na CPU e deixa a GPU para o modelo de texto
        r = requests.post(f"{self.base}/api/embed", json=payload, timeout=900)
        r.raise_for_status()
        v = np.asarray(r.json()["embeddings"], dtype=np.float32)
        v /= np.linalg.norm(v, axis=1, keepdims=True) + 1e-12
        return v

    def modelo_instalado(self) -> bool:
        r = requests.get(f"{self.base}/api/tags", timeout=10)
        r.raise_for_status()
        nomes = {m["name"] for m in r.json().get("models", [])}
        return self.modelo in nomes or f"{self.modelo}:latest" in nomes
