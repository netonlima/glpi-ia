"""Histórico de uso: cada pergunta vira uma linha em logs\\uso\\uso-AAAA-MM.csv (abre no Excel).

Só fica na máquina da IA: a página não serve essa pasta. Quem pergunta pelo plugin do GLPI aparece pelo
login do GLPI; pela página da IA (ou pela API), pelo IP do computador.
"""
import csv
import logging
import re
import threading
from datetime import date, datetime

import config

COLUNAS = ["data_hora", "origem", "usuario", "acao", "chamado", "modo", "pergunta", "referencias",
           "segundos", "resposta", "erro"]
_NOME = re.compile(r"^uso-(\d{4})-(\d{2})\.csv$")
_trava = threading.Lock()
log = logging.getLogger("historico")


class Historico:
    def __init__(self, cfg):
        self.ativado = cfg.getboolean("historico", "ativado", fallback=True)
        self.manter_meses = max(cfg.getint("historico", "manter_meses", fallback=12), 1)
        self.com_resposta = cfg.getboolean("historico", "guardar_resposta", fallback=True)
        self.pasta = config.LOGS / "uso"

    def registrar(self, *, origem: str, usuario: str, acao: str, pergunta: str, chamado=None, modo: str = "",
                  fontes=None, segundos: float = 0, resposta: str = "", erro: str = "") -> None:
        if not self.ativado:
            return
        agora = datetime.now()
        linha = {
            "data_hora": agora.strftime("%Y-%m-%d %H:%M:%S"),
            "origem": origem,
            "usuario": usuario,
            "acao": acao,
            "chamado": chamado or "",
            "modo": modo,
            "pergunta": pergunta,
            "referencias": " | ".join(_referencia(f) for f in (fontes or []) if isinstance(f, dict)),
            "segundos": f"{segundos:.1f}".replace(".", ","),
            "resposta": resposta.strip() if self.com_resposta else "",
            "erro": erro,
        }
        try:
            with _trava:
                self.pasta.mkdir(parents=True, exist_ok=True)
                arquivo = self.pasta / f"uso-{agora:%Y-%m}.csv"
                novo = not arquivo.exists()
                if novo:
                    self._apagar_antigos(agora.date())
                # utf-8-sig e ";": o Excel em português abre com acentos e colunas certas
                with open(arquivo, "a", newline="", encoding="utf-8-sig" if novo else "utf-8") as f:
                    escritor = csv.DictWriter(f, COLUNAS, delimiter=";")
                    if novo:
                        escritor.writeheader()
                    escritor.writerow({k: _seguro(v) for k, v in linha.items()})
        except OSError:
            # o arquivo aberto no Excel fica travado no Windows: perde a linha, mas não a resposta
            log.exception("Não foi possível gravar o histórico de uso")

    def _apagar_antigos(self, hoje: date) -> None:
        limite = hoje.year * 12 + hoje.month - self.manter_meses
        for arquivo in self.pasta.glob("uso-*.csv"):
            m = _NOME.match(arquivo.name)
            if m and int(m[1]) * 12 + int(m[2]) <= limite:
                arquivo.unlink(missing_ok=True)
                log.info("Histórico de uso apagado (mais antigo que %d meses): %s", self.manter_meses, arquivo.name)


def _referencia(fonte: dict) -> str:
    """#123 / KB 7 / Validada nº 3; documentos e consultas de inventário pelo título."""
    if fonte.get("tipo") == "documento" or not fonte.get("referencia"):
        return str(fonte.get("titulo", ""))[:80]
    return str(fonte["referencia"])


def _seguro(valor) -> str:
    """Texto que começa com = + - @ viraria fórmula no Excel."""
    texto = str(valor)
    return "'" + texto if texto[:1] in ("=", "+", "-", "@") else texto
