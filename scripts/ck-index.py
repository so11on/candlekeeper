#!/usr/bin/env python3
"""Mantém um index.md em cada pasta do projeto, para leitura rápida por pessoas e IAs.

  ck-index.py --escrever          cria e atualiza os index.md (preserva descrições escritas)
  ck-index.py --checar            falha se algum índice faltar, estiver desatualizado ou pendente
  ck-index.py --pendentes         lista o que falta descrever e o que mudou desde a descrição
  ck-index.py --confirmar ARQ...  marca como revisada a descrição de arquivos que mudaram

Versão: 5 · fonte: candlekeeper/scripts/ck-index.py (não edite cópias; atualize a fonte)

O que entra: o que o git conhece e não ignora (`git ls-files -co --exclude-standard`),
menos os padrões de `[ignorar]` em `ck-index.toml`.
A tabela entre os marcadores é gerada; o texto acima dela é livre e nunca é sobrescrito.
Arquivo .md com `description:` no frontmatter: o arquivo manda. A descrição do índice sempre vem dele,
sem hash e sem aviso de "mudou desde a descrição" (editar a nota já edita a descrição).
Descrição escrita à mão é preservada. Sem descrição, tenta extrair do arquivo (título do .md,
docstring do .py, primeiro comentário de .ts/.js/.sh); se não der, fica "⚠ descrever".
Cada linha guarda, num comentário invisível, o hash do arquivo quando a descrição foi revisada.
Se o arquivo mudar, ele aparece em --pendentes como "mudou desde a descrição" (aviso, não falha,
a menos que `estrito = true` em ck-index.toml).
O index.md da raiz precisa ter a seção "## Mapa para IA".
Pastas em `[sem_tabela] pastas` (ex.: threads): aparecem no índice-pai e exigem um index.md escrito à mão,
mas os arquivos delas não entram em tabela nem geram pendência (mudam a toda hora; o conteúdo se descreve sozinho).
"""
from __future__ import annotations

import ast
import fnmatch
import hashlib
import re
import subprocess
import sys
import tomllib
from collections import defaultdict
from pathlib import Path
from urllib.parse import quote

INI, FIM = "<!-- indice:inicio -->", "<!-- indice:fim -->"
PADRAO = "Índice gerado. Descreva aqui o papel desta pasta."
PENDENTE = "⚠ descrever"
MAPA = "## Mapa para IA"
LINHA = re.compile(r"^\|\s*\[(?P<nome>[^\]]+)\]\((?P<link>[^)]*)\)\s*\|\s*(?P<desc>.*?)\s*\|\s*$")
HASH = re.compile(r"\s*<!--\s*h:(?P<h>[0-9a-f]{8})\s*-->\s*$")

NOMES_PADRAO = {
    "package.json": "Dependências e scripts do npm",
    "package-lock.json": "Versões travadas das dependências",
    "pnpm-lock.yaml": "Versões travadas das dependências",
    "yarn.lock": "Versões travadas das dependências",
    "tsconfig.json": "Configuração do TypeScript",
    "requirements.txt": "Dependências Python",
    "pyproject.toml": "Projeto Python e dependências",
    ".gitignore": "Arquivos que o git ignora",
    ".dockerignore": "Arquivos fora do contexto de build do Docker",
    ".gitkeep": "Mantém a pasta no git",
    ".gitattributes": "Atributos do git por tipo de arquivo",
    ".editorconfig": "Formatação básica para editores",
    "AGENTS.md": "Instruções para agentes de código",
    "CLAUDE.md": "Faz o Claude Code carregar o AGENTS.md",
    "ck-index.toml": "Configuração dos índices (ck-index)",
    "Dockerfile": "Imagem Docker",
    "LICENSE": "Licença",
    "pre-commit": "Hook do git: confere segredos e índices antes do commit",
    ".env.example": "Modelo das variáveis de ambiente, sem valores reais",
    "checks.yml": "CI: confere índices e segredos em todo push e PR",
    "claude.yml": "Claude Code no GitHub Actions: responde a @claude em issues e PRs",
}


def raiz() -> Path:
    out = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    if out.returncode != 0:
        sys.exit("ck-index: rode dentro de um repositório git")
    return Path(out.stdout.strip())


def config(r: Path) -> dict:
    f = r / "ck-index.toml"
    if not f.exists():
        return {}
    return tomllib.loads(f.read_text(encoding="utf8"))


def git_arquivos(r: Path, ignorar: list[str]) -> list[str]:
    out = subprocess.run(
        ["git", "ls-files", "-co", "--exclude-standard", "-z"],
        cwd=r, capture_output=True, check=True,
    ).stdout.decode()
    arquivos = []
    for p in out.split("\0"):
        if not p or not (r / p).is_file():
            continue
        if any(fnmatch.fnmatch(p, pad) or fnmatch.fnmatch(Path(p).name, pad) for pad in ignorar):
            continue
        arquivos.append(p)
    return sorted(arquivos)


def hash_de(p: Path) -> str:
    try:
        return hashlib.sha1(p.read_bytes()).hexdigest()[:8]
    except OSError:
        return "00000000"


def descricao_do_frontmatter(p: Path) -> str:
    """`description:` do frontmatter de um .md; vazio se não houver"""
    if p.suffix.lower() not in {".md", ".markdown"}:
        return ""
    try:
        linhas = p.read_text(encoding="utf8", errors="ignore").splitlines()[:40]
    except OSError:
        return ""
    if not linhas or linhas[0].strip() != "---":
        return ""
    for l in linhas[1:]:
        if l.strip() == "---":
            break
        if l.startswith("description:"):
            d = l.split(":", 1)[1].strip().strip("\"'").replace("|", "/")
            return d if len(d) <= 200 else d[:199].rstrip() + "…"  # descrição longa (ex.: SKILL.md) não vira parede no índice
    return ""


def descricao_de_arquivo(p: Path, nomes: dict, extensoes: dict) -> str:
    if p.name in nomes:
        return nomes[p.name]
    ext = p.suffix.lower()
    try:
        if ext in {".md", ".markdown"}:
            texto = p.read_text(encoding="utf8", errors="ignore")
            linhas = texto.splitlines()[:40]
            if linhas and linhas[0].strip() == "---":  # frontmatter: usa description/name
                for l in linhas[1:]:
                    if l.strip() == "---":
                        break
                    if l.startswith("description:"):
                        return l.split(":", 1)[1].strip().strip("\"'")[:160]
            for l in linhas:
                if l.startswith("# "):
                    return l[2:].strip()
        elif ext == ".py":
            doc = ast.get_docstring(ast.parse(p.read_text(encoding="utf8", errors="ignore")))
            if doc:
                return doc.strip().splitlines()[0].strip()
        elif ext in {".ts", ".tsx", ".mjs", ".js", ".cjs", ".sh", ".css", ".yml", ".yaml", ".toml"}:
            for l in p.read_text(encoding="utf8", errors="ignore").splitlines()[:6]:
                l = l.strip()
                if l.startswith("//") and not l.startswith("///"):
                    return l.lstrip("/ ").strip()
                if l.startswith("# ") and not l.startswith("#!"):
                    return l[2:].strip()
                if l.startswith("/*"):
                    return l.strip("/* ").strip()
    except (SyntaxError, ValueError, OSError):
        pass
    return extensoes.get(ext, "")


def intro_da_pasta(d: Path) -> str:
    idx = d / "index.md"
    if not idx.exists():
        return ""
    for l in idx.read_text(encoding="utf8").split(INI)[0].splitlines():
        l = l.strip()
        if l and not l.startswith("#") and not l.startswith("<!--") and l != PADRAO:
            return l
    return ""


def dona_sem_tabela(rel: str, sem_tabela: set[str]) -> str | None:
    for s in sem_tabela:
        if rel.startswith(s + "/"):
            return s
    return None


def montar(r: Path, ignorar: list[str], sem_tabela: set[str] = frozenset()) -> dict[Path, dict]:
    pastas: dict[Path, dict] = defaultdict(lambda: {"arquivos": set(), "subpastas": set()})
    for rel in git_arquivos(r, ignorar):
        dona = dona_sem_tabela(rel, sem_tabela)
        if dona:  # a pasta existe e entra no índice-pai, mas o arquivo não vai para tabela nenhuma
            p = Path(dona) / "index.md"
            pastas[p.parent]
        else:
            p = Path(rel)
            if p.name == "index.md":
                continue
            pastas[p.parent]["arquivos"].add(p.name)
        for pai in p.parents:
            if pai == Path("."):
                break
            pastas[pai.parent]["subpastas"].add(pai.name)
    pastas.setdefault(Path("."), {"arquivos": set(), "subpastas": set()})
    # pasta cujo index.md o git ignora (ex.: cache/* com só um .gitkeep): o índice nunca chegaria ao repositório
    candidatos = "\n".join((p / "index.md").as_posix() for p in pastas if p != Path("."))
    ignorados = subprocess.run(["git", "check-ignore", "--stdin"], cwd=r, input=candidatos,
                               capture_output=True, text=True).stdout.split()
    for idx in ignorados:
        pasta = Path(idx).parent
        pastas.pop(pasta, None)
        pastas.get(pasta.parent, {"subpastas": set()})["subpastas"].discard(pasta.name)
    return pastas


def linhas_existentes(idx: Path) -> dict[str, tuple[str, str | None]]:
    """nome -> (descrição, hash revisado ou None)"""
    if not idx.exists():
        return {}
    achado = {}
    for l in idx.read_text(encoding="utf8").splitlines():
        m = LINHA.match(l)
        if not m:
            continue
        desc, h = m["desc"], None
        mh = HASH.search(desc)
        if mh:
            h, desc = mh["h"], desc[: mh.start()].rstrip()
        achado[m["nome"].rstrip("/")] = (desc, h)
    return achado


class Indice:
    def __init__(self, r: Path):
        self.r = r
        cfg = config(r)
        self.nomes = {**NOMES_PADRAO, **cfg.get("nomes", {})}
        self.extensoes = cfg.get("extensoes", {})
        self.ignorar = cfg.get("ignorar", {}).get("padroes", [])
        self.estrito = bool(cfg.get("estrito", False))
        self.sem_tabela = {s.strip("/") for s in cfg.get("sem_tabela", {}).get("pastas", [])}
        self.pastas = montar(r, self.ignorar, self.sem_tabela)
        self.confirmar: set[str] = set()

    def render(self, pasta: Path) -> tuple[str, list[str], list[str]]:
        """devolve (texto, pendentes, mudados)"""
        dados = self.pastas[pasta]
        d = self.r / pasta
        idx = d / "index.md"
        antigas = linhas_existentes(idx)
        pend, mud = [], []

        titulo = "Índice do projeto" if pasta == Path(".") else f"{pasta.as_posix()}/"
        antes = idx.read_text(encoding="utf8").split(INI)[0].rstrip() if idx.exists() else ""
        if not antes.strip():
            antes = f"# {titulo}\n\n{PADRAO}"
            if pasta == Path("."):
                antes += f"\n\n{MAPA}\n\n- Propósito: {PENDENTE}\n"

        linhas = ["| Item | O que é |", "|---|---|"]
        for sub in sorted(dados["subpastas"], key=str.lower):
            desc = antigas.get(sub, ("", None))[0]
            if not desc or desc.startswith("⚠"):
                desc = intro_da_pasta(d / sub)
                for guia in ("SKILL.md", "README.md"):  # pasta com guia próprio: usa a descrição dele
                    if not desc and guia in self.pastas.get(pasta / sub, {"arquivos": set()})["arquivos"]:
                        desc = descricao_de_arquivo(d / sub / guia, self.nomes, self.extensoes)
                desc = desc or PENDENTE
            if desc.startswith("⚠"):
                pend.append(f"{(pasta / sub).as_posix()}/  (descreva no topo de {(pasta / sub / 'index.md').as_posix()})")
            linhas.append(f"| [{sub}/]({quote(sub)}/index.md) | {desc} |")
        for nome in sorted(dados["arquivos"], key=str.lower):
            rel = (pasta / nome).as_posix()
            atual = hash_de(d / nome)
            desc, h = antigas.get(nome, ("", None))
            propria = descricao_do_frontmatter(d / nome)
            if propria:  # o arquivo manda: sem hash, sem aviso de mudança
                desc, h = propria, atual
            elif not desc or desc.startswith("⚠"):
                desc = descricao_de_arquivo(d / nome, self.nomes, self.extensoes) or PENDENTE
                h = atual
            if h is None or rel in self.confirmar:
                h = atual
            if desc.startswith("⚠"):
                pend.append(rel)
            elif h != atual:
                mud.append(rel)
            linhas.append(f"| [{nome}]({quote(nome)}) | {desc} <!-- h:{h} --> |")
        return f"{antes}\n\n{INI}\n" + "\n".join(linhas) + f"\n{FIM}\n", pend, mud

    def rodar(self, modo: str) -> int:
        problemas, pendentes, mudados = [], [], []
        # mais fundas primeiro: a pasta-mãe lê a descrição do index.md da filha já escrito
        for pasta in sorted(self.pastas, key=lambda p: (-len(p.parts), p.as_posix())):
            idx = self.r / pasta / "index.md"
            if pasta.as_posix() in self.sem_tabela:  # index.md escrito à mão, sem tabela gerada
                if not idx.exists():
                    if modo in {"--escrever", "--confirmar"}:
                        idx.parent.mkdir(parents=True, exist_ok=True)
                        idx.write_text(f"# {pasta.as_posix()}/\n\n{PENDENTE}: explique o papel desta pasta e como listar o conteúdo.\n", encoding="utf8")
                    else:
                        problemas.append(f"falta {idx.relative_to(self.r)} (pasta sem tabela: escreva à mão)")
                        continue
                if PENDENTE in idx.read_text(encoding="utf8"):
                    pendentes.append(f"{pasta.as_posix()}/  (escreva {idx.relative_to(self.r)})")
                continue
            novo, pend, mud = self.render(pasta)
            pendentes += pend
            mudados += mud
            if modo in {"--escrever", "--confirmar"}:
                if not idx.exists() or idx.read_text(encoding="utf8") != novo:
                    idx.write_text(novo, encoding="utf8")
            elif not idx.exists():
                problemas.append(f"falta {idx.relative_to(self.r)}")
            elif idx.read_text(encoding="utf8") != novo:
                problemas.append(f"desatualizado {idx.relative_to(self.r)}")
        raiz_idx = self.r / "index.md"
        sem_mapa = not raiz_idx.exists() or MAPA not in raiz_idx.read_text(encoding="utf8")

        if modo in {"--escrever", "--confirmar"}:
            print(f"{len(self.pastas)} índices escritos; {len(pendentes)} pendentes; {len(mudados)} mudaram desde a descrição")
            return 0
        if modo == "--pendentes":
            if sem_mapa:
                print(f"index.md da raiz sem a seção '{MAPA}'")
            for p in pendentes:
                print(f"descrever  {p}")
            for p in mudados:
                print(f"revisar    {p}  (mudou; confira a descrição e rode --confirmar {p})")
            return 0
        # --checar
        falhou = bool(problemas or pendentes or sem_mapa or (self.estrito and mudados))
        if problemas:
            print("Índices desatualizados (rode ck-index --escrever):")
            print("\n".join(f"  {p}" for p in problemas))
        if pendentes:
            print("Sem descrição (escreva na tabela do index.md ou no topo do arquivo):")
            print("\n".join(f"  {p}" for p in pendentes))
        if sem_mapa:
            print(f"index.md da raiz precisa da seção '{MAPA}'")
        if mudados:
            print(f"{'Erro' if self.estrito else 'Aviso'}: {len(mudados)} arquivo(s) mudaram desde a descrição (ck-index --pendentes)")
        if not falhou:
            print(f"{len(self.pastas)} índices conferem")
        return 1 if falhou else 0


def main(argv: list[str]) -> int:
    modo = argv[1] if len(argv) > 1 else "--checar"
    if modo not in {"--escrever", "--checar", "--pendentes", "--confirmar"}:
        print(__doc__)
        return 2
    r = raiz()
    ind = Indice(r)
    if modo == "--confirmar":
        if len(argv) < 3:
            print("informe os arquivos: ck-index --confirmar caminho/arquivo ...")
            return 2
        ind.confirmar = {Path(a).resolve().relative_to(r.resolve()).as_posix() for a in argv[2:]}
    return ind.rodar(modo)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
