"""Lê do terminal do dono num processo à parte, que o Windows proíbe de abrir programas.

`MetaTrader5.initialize` abre o terminal se ele estiver fechado, mesmo que tenha fechado um instante antes. Neste processo
não consegue: na pior das hipóteses a leitura falha. Também só passam as funções de leitura desta lista.
"""

from __future__ import annotations

import os
import pickle
import platform
import struct
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

from tradebrain.data import DataError

FUNCOES = {"initialize", "last_error", "terminal_info", "account_info", "symbol_info", "symbol_select", "symbols_get",
           "copy_rates_from_pos", "copy_ticks_from", "copy_ticks_range"}


def _envia(canal, coisa) -> None:
    dados = pickle.dumps(coisa)
    canal.write(struct.pack("<Q", len(dados)) + dados)
    canal.flush()


def _recebe(canal):
    cabeca = canal.read(8)
    if len(cabeca) < 8:
        raise EOFError
    tamanho = struct.unpack("<Q", cabeca)[0]
    dados = canal.read(tamanho)
    if len(dados) < tamanho:
        raise EOFError
    return pickle.loads(dados)


# ---------------------------------------------------------------- deste lado


class Leitor:
    """Usa-se como o módulo MetaTrader5, mas só para ler."""

    def __init__(self):
        ambiente = os.environ | {"PYTHONPATH": os.pathsep.join(x for x in (str(Path(__file__).parent.parent), os.environ.get("PYTHONPATH")) if x)}
        self._p = subprocess.Popen([sys.executable, "-m", "cerebro.leitor"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=ambiente,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            erro = self._resposta()
            if erro:
                raise DataError(erro)
        except BaseException:
            self.shutdown()
            raise

    def _resposta(self):
        try:
            return _recebe(self._p.stdout)
        except EOFError:
            raise DataError("a leitura do MT5 parou a meio") from None

    def _pede(self, nome: str, args=None, opcoes=None):
        try:
            _envia(self._p.stdin, (nome, args, opcoes))
        except OSError:
            raise DataError("a leitura do MT5 parou a meio") from None
        bem, valor = self._resposta()
        if not bem:
            raise DataError(valor)
        return valor

    def __getattr__(self, nome: str):
        if nome.startswith("_"):
            raise AttributeError(nome)
        if nome in FUNCOES:
            return lambda *args, **opcoes: self._pede(nome, args, opcoes)
        return self._pede(nome)

    def shutdown(self) -> None:
        """Acaba o processo que lê, e com ele a ligação."""
        for canal in (self._p.stdin, self._p.stdout):
            try:
                canal.close()
            except OSError:
                pass
        try:
            self._p.wait(5)
        except subprocess.TimeoutExpired:
            self._p.kill()
            self._p.wait()


# ---------------------------------------------------------------- do lado do processo que lê


def _proibir_programas() -> None:
    """Põe este processo num grupo do Windows com lugar só para ele, e confirma que já não consegue abrir outro."""
    if platform.system() != "Windows":
        return
    import ctypes
    from ctypes import wintypes as w

    class Limites(ctypes.Structure):
        _fields_ = [("tempo_processo", ctypes.c_int64), ("tempo_grupo", ctypes.c_int64), ("opcoes", w.DWORD), ("memoria_min", ctypes.c_size_t),
                    ("memoria_max", ctypes.c_size_t), ("processos", w.DWORD), ("afinidade", ctypes.c_size_t), ("prioridade", w.DWORD), ("escalonamento", w.DWORD)]

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateJobObjectW.restype, k.CreateJobObjectW.argtypes = w.HANDLE, (ctypes.c_void_p, w.LPCWSTR)
    k.SetInformationJobObject.argtypes = (w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD)
    k.AssignProcessToJobObject.argtypes = (w.HANDLE, w.HANDLE)
    k.GetCurrentProcess.restype = w.HANDLE
    grupo, limites = k.CreateJobObjectW(None, None), Limites(opcoes=0x8, processos=1)  # JOB_OBJECT_LIMIT_ACTIVE_PROCESS
    if not (grupo and k.SetInformationJobObject(grupo, 2, ctypes.byref(limites), ctypes.sizeof(limites)) and k.AssignProcessToJobObject(grupo, k.GetCurrentProcess())):
        raise DataError(f"o Windows não deixou isolar a leitura do MT5 (erro {ctypes.get_last_error()}), por isso não leio nada")
    try:
        prova = subprocess.Popen([os.environ.get("COMSPEC", "cmd.exe"), "/c", "exit 0"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        return
    if prova.wait(30) == 0:
        raise DataError("a leitura do MT5 não ficou isolada, por isso não leio nada")


def _simples(x):
    """As fichas do MT5 não passam de um processo para outro: vão como objetos comuns."""
    if hasattr(x, "_asdict"):
        return SimpleNamespace(**x._asdict())
    if isinstance(x, (tuple, list)):
        return tuple(_simples(y) for y in x)
    return x


def servir() -> None:
    entrada, saida = sys.stdin.buffer, sys.stdout.buffer
    sys.stdout = sys.stderr  # nada mais pode escrever no canal
    try:
        _proibir_programas()
        import MetaTrader5 as mt5
    except ImportError:
        return _envia(saida, 'falta o pacote do MT5: pip install "MetaTrader5"')
    except DataError as erro:
        return _envia(saida, str(erro))
    _envia(saida, "")
    while True:
        try:
            nome, args, opcoes = _recebe(entrada)
        except EOFError:
            return
        try:
            if args is None and not nome.isupper() or args is not None and nome not in FUNCOES:
                raise ValueError(f"{nome} não é uma leitura")
            valor = getattr(mt5, nome)
            _envia(saida, (True, _simples(valor if args is None else valor(*args, **opcoes))))
        except Exception as erro:
            _envia(saida, (False, f"o MT5 recusou {nome}: {erro}"))


if __name__ == "__main__":
    servir()
