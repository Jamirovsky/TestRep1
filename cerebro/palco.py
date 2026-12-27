"""O palco: tudo o que o cérebro faz, no momento em que o faz, para a interface mostrar.

Vive em memória e guarda os últimos acontecimentos. O que tem de durar está em `brain.db`.
"""

from __future__ import annotations

import threading
import time
from collections import deque

LIMITE = 3000


class Palco:
    def __init__(self):
        self._tudo: deque = deque(maxlen=LIMITE)
        self._n = 0
        self._trinco = threading.Lock()
        self.agora: dict = {"etapa": "parado", "porque": "", "mercado": None, "desde": time.time()}

    def emitir(self, tipo: str, **dados) -> None:
        with self._trinco:
            self._n += 1
            self._tudo.append({"n": self._n, "t": time.time(), "tipo": tipo, **dados})

    def etapa(self, etapa: str, porque: str = "", mercado: str | None = None, **extra) -> None:
        """Muda o que o cérebro está a fazer agora."""
        self.agora = {"etapa": etapa, "porque": porque, "mercado": mercado, "desde": time.time(), **extra}
        self.emitir("etapa", **self.agora)

    def progresso(self, feito: int, de: int, texto: str = "") -> None:
        self.agora = {**self.agora, "feito": feito, "de": de, "texto": texto}

    def desde(self, n: int, limite: int = 400) -> dict:
        """O que aconteceu depois do acontecimento `n`. Se `n` é de outra execução, recomeça."""
        with self._trinco:
            if n > self._n:
                n = 0
            novos = [e for e in self._tudo if e["n"] > n][-limite:]
            return {"n": self._n, "agora": self.agora, "novos": novos}
