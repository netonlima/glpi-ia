"""Leitura do config.ini."""
import configparser
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent
DADOS = BASE / "dados"
LOGS = BASE / "logs"
DADOS.mkdir(exist_ok=True)
LOGS.mkdir(exist_ok=True)


def carregar() -> configparser.ConfigParser:
    caminho = BASE / "config.ini"
    if not caminho.exists():
        sys.exit("config.ini não encontrado. Copie config.exemplo.ini para config.ini e preencha.")
    cfg = configparser.ConfigParser(inline_comment_prefixes=(";", "#"))
    # aceita sim/não além de yes/no/true/false
    cfg.BOOLEAN_STATES = {**configparser.ConfigParser.BOOLEAN_STATES,
                          "sim": True, "s": True, "nao": False, "não": False, "n": False}
    cfg.read(caminho, encoding="utf-8-sig")  # aceita arquivo salvo com ou sem BOM (Bloco de Notas)
    return cfg
