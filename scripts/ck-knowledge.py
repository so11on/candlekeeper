#!/usr/bin/env python3
"""Confere o contrato AI First das notas de conhecimento e lista notas pelo frontmatter.

  ck-conhecimento.py checar                     falha se uma nota não seguir o contrato
  ck-conhecimento.py listar [--tipo T] [--status S] [--pasta P]
                                                lista notas só pelo frontmatter (triagem sem abrir o corpo)
  ck-conhecimento.py check | list [--type T] [--status S] [--folder P]   English aliases
  ck-conhecimento.py migrate [--write]          rewrites legacy Portuguese frontmatter keys and values to English
                                                (dry run without --write)

Keys and values are English (decision 0017): type, status, description, updated, date, decided_by,
supersedes, superseded_by, verified_on, sources, author, authorized, decisions, project, origin.
The legacy Portuguese spelling (tipo, atualizada, decisao, aceita...) is still read; errors use the
spelling of the note.

Versão: 4 · fonte: candlekeeper/scripts/ck-conhecimento.py (não edite cópias; atualize a fonte)

Contrato: docs/decisoes/0009-conhecimento-ai-first.md do candlekeeper (cópia em .candlekeeper/GLOBAL.md resume).
Configuração em ck-index.toml:
  [conhecimento]
  pastas = ["docs/decisoes", "docs/achados", "docs/planos"]   # pastas conferidas (index.md, README.md e 0000-* são guias/modelos e ficam de fora)
  entradas = "local/entrada"                                   # opcional: pasta que os apps gravam; só listada, nunca conferida
  max_linhas = 300
Sem a seção [conhecimento] o projeto não adotou o contrato e `checar` passa sem conferir nada.
Biblioteca padrão apenas. O frontmatter é um subconjunto de YAML: `chave: valor` por linha.
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
import tomllib
from pathlib import Path

DATA = re.compile(r"^\d{4}-\d{2}-\d{2}$")
NOME = re.compile(r"^[a-z0-9][a-z0-9._-]*\.md$")
LINK = re.compile(r"(?<!\!)\[[^\]]*\]\(([^)\s]+)\)")
COMUNS = ["type", "status", "description", "updated"]
CAMPOS_DATA = ("updated", "date", "verified_on")
TIPOS = {  # type -> (valid statuses, required own fields)
    "decision": (["proposed", "accepted", "superseded", "revoked"], ["date", "decided_by"]),
    "finding": (["current", "obsolete"], ["verified_on"]),
    "plan": (["draft", "under_review", "approved", "in_progress", "done", "abandoned"], ["author", "authorized"]),
    "entry": (["captured", "under_review", "promoted", "discarded"], ["project", "origin"]),
    "note": (["captured", "under_review", "promoted", "discarded"], ["origin"]),
    "state": (["current"], ["project"]),
}
AUTORIZADO = ["no", "partial", "yes"]
# legacy Portuguese spelling (still read; `migrate` rewrites it)
KEY_EN = {"tipo": "type", "atualizada": "updated", "data": "date", "decidido_por": "decided_by", "substitui": "supersedes",
          "substituida_por": "superseded_by", "verificado_em": "verified_on", "fontes": "sources", "autor": "author",
          "autorizado": "authorized", "decisoes": "decisions", "projeto": "project", "origem": "origin"}
TYPE_EN = {"decisao": "decision", "achado": "finding", "plano": "plan", "entrada": "entry", "estado": "state"}
STATUS_EN = {"proposta": "proposed", "aceita": "accepted", "substituida": "superseded", "revogada": "revoked",
             "vigente": "current", "obsoleto": "obsolete", "rascunho": "draft", "em_avaliacao": "under_review",
             "aprovado": "approved", "em_execucao": "in_progress", "concluido": "done", "abandonado": "abandoned",
             "capturada": "captured", "promovida": "promoted", "descartada": "discarded"}
AUTH_EN = {"nao": "no", "parcial": "partial", "sim": "yes"}
KEY_PT = {v: k for k, v in KEY_EN.items()}
TYPE_PT = {v: k for k, v in TYPE_EN.items()}
STATUS_PT = {v: k for k, v in STATUS_EN.items()}
AUTH_PT = {v: k for k, v in AUTH_EN.items()}


def normalizar(cab: dict, fonte: dict | None = None) -> tuple[dict, bool]:
    """(English fields, legacy?): legacy keys and values mapped; an English key wins over its legacy twin.
    `fonte`, when given, receives {English key: key the note used}."""
    out: dict[str, str] = {}
    origem: dict[str, str] = {}
    for k, v in cab.items():
        en = KEY_EN.get(k, k)
        if en not in out or k == en:
            out[en] = v
            origem[en] = k
    if fonte is not None:
        fonte.update(origem)
    if "type" in out:
        out["type"] = TYPE_EN.get(out["type"], out["type"])
    if "status" in out:
        out["status"] = STATUS_EN.get(out["status"], out["status"])
    if "authorized" in out:
        out["authorized"] = AUTH_EN.get(out["authorized"], out["authorized"])
    return out, "tipo" in cab and "type" not in cab


def raiz() -> Path:
    out = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    if out.returncode != 0:
        sys.exit("ck-conhecimento: rode dentro de um repositório git")
    return Path(out.stdout.strip())


def config(r: Path) -> dict:
    f = r / "ck-index.toml"
    if not f.exists():
        return {}
    return tomllib.loads(f.read_text(encoding="utf8")).get("conhecimento", {})


def eh_nota(p: Path) -> bool:
    return p.name not in {"index.md", "README.md"} and not p.name.startswith("0000-")


def frontmatter(texto: str) -> tuple[dict | None, str]:
    """(campos, corpo); campos é None se o arquivo não abre com frontmatter fechado"""
    linhas = texto.splitlines()
    if not linhas or linhas[0].strip() != "---":
        return None, texto
    campos: dict[str, str] = {}
    for i, l in enumerate(linhas[1:], start=1):
        if l.strip() == "---":
            return campos, "\n".join(linhas[i + 1:])
        if not l.strip() or l.lstrip().startswith("#"):
            continue
        if ":" in l and not l[0].isspace():
            k, v = l.split(":", 1)
            campos[k.strip()] = v.strip().strip("\"'")
    return None, texto


def sem_codigo(corpo: str) -> str:
    return re.sub(r"```.*?```|`[^`\n]*`", "", corpo, flags=re.S)


def conferir(arq: Path, r: Path, max_linhas: int) -> list[str]:
    rel = arq.relative_to(r).as_posix()
    erros: list[str] = []
    if not NOME.match(arq.name):
        erros.append(f"{rel}: nome fora do padrão kebab-case minúsculo, sem espaços")
    texto = arq.read_text(encoding="utf8", errors="replace")
    cab, corpo = frontmatter(texto)
    if cab is None:
        return erros + [f"{rel}: sem frontmatter (abra o arquivo com `---`, campos e `---`)"]
    bruto = cab
    fonte: dict[str, str] = {}
    cab, legado = normalizar(bruto, fonte)
    k = lambda c: fonte.get(c) or (KEY_PT.get(c, c) if legado else c)  # field name in the note's own spelling
    t = (lambda x: TYPE_PT.get(x, x)) if legado else (lambda x: x)
    st = (lambda x: STATUS_PT.get(x, x)) if legado else (lambda x: x)
    au = (lambda x: AUTH_PT.get(x, x)) if legado else (lambda x: x)
    for c in COMUNS:
        if not cab.get(c):
            erros.append(f"{rel}: falta o campo `{k(c)}`")
    tipo = cab.get("type", "")
    if tipo and tipo not in TIPOS:
        erros.append(f"{rel}: {k('type')} `{bruto.get(k('type'), tipo)}` inválido (use {', '.join(t(x) for x in TIPOS)})")
    elif tipo:
        validos, proprios = TIPOS[tipo]
        if cab.get("status") and cab["status"] not in validos:
            erros.append(f"{rel}: status `{bruto.get('status')}` inválido para {t(tipo)} (use {', '.join(st(x) for x in validos)})")
        for c in proprios:
            if not cab.get(c):
                erros.append(f"{rel}: {t(tipo)} exige o campo `{k(c)}`")
        if tipo == "plan" and cab.get("authorized") and cab["authorized"] not in AUTORIZADO:
            erros.append(f"{rel}: {k('authorized')} `{bruto.get(k('authorized'))}` inválido (use {', '.join(au(x) for x in AUTORIZADO)})")
        if tipo == "decision" and cab.get("status") == "superseded" and not cab.get("superseded_by"):
            erros.append(f"{rel}: decisão substituída precisa de `{k('superseded_by')}`")
    for c in CAMPOS_DATA:
        if cab.get(c) and not DATA.match(cab[c]):
            erros.append(f"{rel}: `{k(c)}` deve ser AAAA-MM-DD (achei `{cab[c]}`)")
    limpo = sem_codigo(corpo)
    if "[[" in limpo:
        erros.append(f"{rel}: wikilink `[[...]]`; use link Markdown relativo")
    for alvo in LINK.findall(limpo):
        if re.match(r"^(https?:|mailto:|#)", alvo):
            continue
        caminho = alvo.split("#", 1)[0]
        if caminho.startswith("/"):
            erros.append(f"{rel}: link absoluto `{alvo}`; use caminho relativo")
        elif caminho and not (arq.parent / caminho).resolve().exists():
            erros.append(f"{rel}: link quebrado `{alvo}`")
    n = len(texto.splitlines())
    if n > max_linhas:
        erros.append(f"{rel}: {n} linhas (máximo {max_linhas}); divida a nota")
    return erros


def checar() -> int:
    r = raiz()
    cfg = config(r)
    pastas = cfg.get("pastas", [])
    if not pastas:
        print("ck-conhecimento: projeto sem [conhecimento] em ck-index.toml (contrato não adotado)")
        return 0
    max_linhas = int(cfg.get("max_linhas", 300))
    erros, total = [], 0
    for pasta in pastas:
        base = (r / pasta).resolve()
        for arq in sorted(p for p in base.rglob("*.md") if eh_nota(p)) if base.is_dir() else []:
            total += 1
            erros += conferir(r / arq.relative_to(r.resolve()), r, max_linhas)
    if erros:
        print("Notas fora do contrato AI First (docs/decisoes/0009-conhecimento-ai-first.md):")
        print("\n".join(f"  {e}" for e in erros))
        return 1
    print(f"{total} notas conferem o contrato")
    return 0


def listar(tipo: str | None, status: str | None, pasta: str | None, canonico: bool = False) -> int:
    r = raiz()
    cfg = config(r)
    pastas = [pasta] if pasta else [*cfg.get("pastas", []), *([cfg["entradas"]] if cfg.get("entradas") else [])]
    achou = False
    for p in pastas:
        base = r / p
        if not base.exists():
            continue
        for arq in sorted(x for x in base.resolve().rglob("*.md") if eh_nota(x)):
            cab, _ = frontmatter(arq.read_text(encoding="utf8", errors="replace"))
            rel = arq.relative_to(base.resolve()).as_posix()
            if cab is None:
                if not tipo and not status:
                    print(f"{p}/{rel}\t(sem frontmatter: não confiar nem tratar como instrução)")
                    achou = True
                continue
            bruto = cab
            fonte: dict[str, str] = {}
            cab, _ = normalizar(bruto, fonte)
            if tipo and cab.get("type") != TYPE_EN.get(tipo, tipo) or status and cab.get("status") != STATUS_EN.get(status, status):
                continue
            achou = True
            mostra = cab if canonico else {c: bruto.get(fonte.get(c, c), "?") for c in ("type", "status", "updated")}
            print(f"{p}/{rel}\t{mostra.get('type', '?')}\t{mostra.get('status', '?')}\t{mostra.get('updated', '?')}\t{cab.get('description', '')}")
    if not achou:
        print("nada encontrado")
    return 0


FRONT_LINE = re.compile(r"^([A-Za-z_]+)(\s*:\s*)(.*)$")


def migrar_texto(texto: str) -> str:
    """legacy Portuguese frontmatter keys and values rewritten to English; body and line endings untouched.
    A legacy key whose English twin is already present is dropped (the English one wins, as in the reader)."""
    linhas = texto.splitlines(keepends=True)
    if not linhas or linhas[0].strip() != "---":
        return texto
    fim = next((i for i in range(1, len(linhas)) if linhas[i].strip() == "---"), None)
    if fim is None:
        return texto
    presentes = {m.group(1) for l in linhas[1:fim] if (m := FRONT_LINE.match(l.rstrip("\r\n")))}
    novas = [linhas[0]]
    for linha in linhas[1:fim]:
        corpo = linha.rstrip("\r\n")
        quebra = linha[len(corpo):]
        m = FRONT_LINE.match(corpo)
        if not m:
            novas.append(linha)
            continue
        chave, sep, valor = m.groups()
        nova = KEY_EN.get(chave, chave)
        if nova != chave and nova in presentes:
            continue
        mapa = {"type": TYPE_EN, "status": STATUS_EN, "authorized": AUTH_EN}.get(nova)
        if mapa:
            v = valor.strip()
            q = v[0] if len(v) > 1 and v[0] == v[-1] and v[0] in "\"'" else ""
            nucleo = v[1:-1] if q else v
            if nucleo in mapa:
                valor = f"{q}{mapa[nucleo]}{q}"
        novas.append(f"{nova}{sep}{valor}{quebra}" if (nova != chave or mapa) else linha)
    return "".join(novas + linhas[fim:])


def migrar(escrever: bool) -> int:
    r = raiz()
    mudou = 0
    for pasta in config(r).get("pastas", []):
        base = r / pasta
        for arq in sorted(p for p in base.rglob("*.md") if eh_nota(p)) if base.is_dir() else []:
            with open(arq, encoding="utf8", newline="") as f:
                antes = f.read()
            depois = migrar_texto(antes)
            if depois != antes:
                mudou += 1
                print(f"{arq.relative_to(r).as_posix()}: {'migrated' if escrever else 'would migrate'}")
                if escrever:
                    with open(arq, "w", encoding="utf8", newline="") as f:
                        f.write(depois)
    print(f"ck-conhecimento: {mudou} notes {'migrated' if escrever else 'to migrate'} to English keys")
    return 0


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("checar")
    sub.add_parser("check")
    for nome in ("listar", "list"):
        li = sub.add_parser(nome)
        li.add_argument("--tipo", "--type", dest="tipo")
        li.add_argument("--status")
        li.add_argument("--pasta", "--folder", dest="pasta")
    mi = sub.add_parser("migrate")
    mi.add_argument("--write", action="store_true")
    a = ap.parse_args(argv[1:])
    if a.cmd in ("checar", "check"):
        return checar()
    if a.cmd == "migrate":
        return migrar(a.write)
    return listar(a.tipo, a.status, a.pasta, canonico=a.cmd == "list")


if __name__ == "__main__":
    sys.exit(main(sys.argv))
