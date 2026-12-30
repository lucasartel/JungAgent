"""Testes da Carta de Responsabilidades Humanistas (docs, README, site publico).

Offline e sem FastAPI: as paginas sao renderizadas com Jinja2 diretamente e as
rotas de ``main.py`` sao verificadas por AST (a suite estuba fastapi/uvicorn).
"""
from __future__ import annotations

import ast
import html
import re
from pathlib import Path

import pytest
from jinja2 import Environment, FileSystemLoader

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
TEMPLATES = ROOT / "admin_web" / "templates"
PT_MD = DOCS / "CARTA_DE_RESPONSABILIDADES_HUMANISTAS.md"
EN_MD = DOCS / "HUMANIST_RESPONSIBILITIES_CHARTER.md"
MASTER = DOCS / "DOCUMENTO_MESTRE_EMULACAO_COGNITIVA_V2.md"
README = ROOT / "README.md"
HOME = TEMPLATES / "home.html"
SITE = ROOT / "site" / "index.html"
NEW_FILES = [
    PT_MD,
    EN_MD,
    TEMPLATES / "charter.html",
    TEMPLATES / "partials" / "charter_text_en.html",
    TEMPLATES / "partials" / "charter_text_pt.html",
    Path(__file__),
]
PRINCIPLE = {
    "en": "the development of artificial interiority must serve the preservation and flourishing of human interiority",
    "pt": "o desenvolvimento da interioridade artificial deve estar a serviço da preservação e do florescimento da interioridade humana",
}
ARTICLE_TITLES = {
    "en": ["Human dignity and freedom", "Respect for otherness", "Integrity of human relationships",
           "Consent as architecture", "Sovereignty over memory", "Provenance and epistemic honesty",
           "Justice, inclusion and democratization", "Development of human capacities",
           "Plurality and humility", "Scientific integrity and transparency", "The cost of silence",
           "Governance and permanent responsibility"],
    "pt": ["Dignidade e liberdade humana", "Respeito à alteridade", "Integridade das relações humanas",
           "Consentimento como arquitetura", "Soberania sobre a memória", "Proveniência e honestidade epistêmica",
           "Justiça, inclusão e democratização", "Desenvolvimento das capacidades humanas",
           "Pluralidade e humildade", "Integridade científica e transparência", "Custo do silêncio",
           "Governança e responsabilidade permanente"],
}
FORBIDDEN_DRAFT = ("Rascunho mesclado", "Lume e Dot", "não publicado", "para aprovação de Lucas")


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _env() -> Environment:
    return Environment(loader=FileSystemLoader(str(TEMPLATES)), autoescape=True)


def _render_charter(lang: str) -> str:
    return _env().get_template("charter.html").render(
        request=None,
        lang=lang,
        canonical_url="https://jungagent.org/" + ("carta" if lang == "pt" else "charter"),
        en_url="/charter",
        pt_url="/carta",
        github_url=f"https://github.com/lucasartel/JungAgent/blob/main/docs/{'CARTA_DE_RESPONSABILIDADES_HUMANISTAS' if lang == 'pt' else 'HUMANIST_RESPONSIBILITIES_CHARTER'}.md",
    )


def _render_home() -> str:
    metrics = {"users": 0, "messages": 0, "fragments": 0, "researches": 0, "current_phase": "offline"}
    return _env().get_template("home.html").render(request=None, metrics=metrics)


def _main_functions() -> dict[str, ast.AsyncFunctionDef | ast.FunctionDef]:
    tree = ast.parse(_read(ROOT / "main.py"))
    return {n.name: n for n in tree.body if isinstance(n, (ast.AsyncFunctionDef, ast.FunctionDef))}


def _get_routes() -> dict[str, str]:
    routes: dict[str, str] = {}
    for name, fn in _main_functions().items():
        for dec in fn.decorator_list:
            if (isinstance(dec, ast.Call) and isinstance(dec.func, ast.Attribute)
                    and dec.func.attr == "get" and isinstance(dec.func.value, ast.Name)
                    and dec.func.value.id == "app" and dec.args and isinstance(dec.args[0], ast.Constant)):
                routes[str(dec.args[0].value)] = name
    return routes


def _md_paragraphs(path: Path) -> list[str]:
    paragraphs = []
    for line in _read(path).splitlines():
        if not line.strip() or line.startswith(("#", "*English translation")):
            continue
        paragraphs.append(line.strip().strip("*") if line.startswith("**") else line.strip())
    return paragraphs[1:]  # drops the "Founding commitment | date" subtitle


def _articles_md(path: Path) -> list[str]:
    return re.findall(r"^## Art(?:icle|igo) (\d+)", _read(path), flags=re.M)


# ---------------------------------------------------------------------------
# Rotas publicas e renderizacao (equivalente offline de GET / , /charter, /carta)
# ---------------------------------------------------------------------------

def test_public_routes_are_declared_and_render():
    routes = _get_routes()
    assert {"/", "/charter", "/carta"} <= set(routes)
    assert routes["/charter"] != routes["/carta"]
    assert _render_home() and _render_charter("en") and _render_charter("pt")


def test_charter_routes_are_read_only_without_database():
    functions = _main_functions()
    for name in ("charter_en", "charter_pt", "_charter_response"):
        src = ast.dump(functions[name])
        for forbidden in ("bot_state", "cursor", "execute", "commit", "open", "write", "ExceptHandler"):
            assert forbidden not in src, f"{name} must not use {forbidden}"
    src = ast.get_source_segment(_read(ROOT / "main.py"), functions["_charter_response"])
    assert '"charter.html"' in src and "request" in src
    assert '"en"' in ast.get_source_segment(_read(ROOT / "main.py"), functions["charter_en"])
    assert '"pt"' in ast.get_source_segment(_read(ROOT / "main.py"), functions["charter_pt"])


@pytest.mark.parametrize("lang", ["en", "pt"])
def test_charter_page_has_principle_and_twelve_articles(lang):
    page = _render_charter(lang)
    text = html.unescape(re.sub(r"<[^>]+>", " ", page))
    assert PRINCIPLE[lang] in " ".join(text.split())
    for number, title in enumerate(ARTICLE_TITLES[lang], start=1):
        assert f'id="article-{number}"' in page
        assert html.escape(title, quote=False) in page or title in html.unescape(page)
    assert 'id="preamble"' in page and 'id="declaration"' in page
    assert len(re.findall(r'id="article-\d+"', page)) == 12


@pytest.mark.parametrize("lang", ["en", "pt"])
def test_charter_page_navigation_and_language_toggle(lang):
    page = _render_charter(lang)
    assert 'href="/charter"' in page and 'href="/carta"' in page
    assert ">English<" in page and ">Português<" in page
    assert 'href="/"' in page
    assert "https://github.com/lucasartel/JungAgent/blob/main/docs/" in page
    assert f'<html lang="{"pt-BR" if lang == "pt" else "en"}">' in page
    assert page.lstrip().startswith("<!DOCTYPE html>")


def test_home_has_charter_section_nav_and_footer():
    page = _render_home()
    assert 'id="charter"' in page
    assert "07 / Humanist Responsibilities Charter" in page
    assert page.index('id="vision"') < page.index('id="charter"')
    assert '<a href="#charter">Charter</a>' in page
    assert '<a href="/charter">Charter</a>' in page
    assert 'href="/carta"' in page
    assert "blob/main/docs/HUMANIST_RESPONSIBILITIES_CHARTER.md" in page


def test_home_and_site_index_are_identical():
    assert _read(HOME) == _read(SITE)


# ---------------------------------------------------------------------------
# Arquivos da Carta: existencia, conteudo, ajustes aprovados, paridade
# ---------------------------------------------------------------------------

def test_charter_files_exist_with_twelve_articles():
    for path in (PT_MD, EN_MD):
        assert path.is_file()
        assert _articles_md(path) == [str(i) for i in range(1, 13)]
    assert "## Preâmbulo" in _read(PT_MD) and "## Declaração final" in _read(PT_MD)
    assert "## Preamble" in _read(EN_MD) and "## Final declaration" in _read(EN_MD)


def test_new_files_respect_line_limit():
    for path in NEW_FILES:
        assert len(_read(path).splitlines()) <= 500, path


def test_no_internal_draft_markers_or_freud():
    scanned = [PT_MD, EN_MD, README, HOME, SITE, TEMPLATES / "charter.html",
               TEMPLATES / "partials" / "charter_text_en.html", TEMPLATES / "partials" / "charter_text_pt.html"]
    for path in scanned:
        text = _read(path)
        for marker in FORBIDDEN_DRAFT:
            assert marker not in text, f"{marker!r} in {path.name}"
        assert "Freud" not in text, path.name
    for lang in ("en", "pt"):
        page = _render_charter(lang)
        assert "Freud" not in page and not any(m in page for m in FORBIDDEN_DRAFT)


def test_approved_adjustments_in_canonical_text():
    pt, en = _read(PT_MD), _read(EN_MD)
    assert "**Compromisso fundador | Dezembro de 2026**" in pt
    assert "Jung e Bakhtin" in pt and "Jung and Bakhtin" in en
    art4_pt = pt.split("## Artigo 4º")[1].split("## Artigo 5º")[0]
    assert "deve ter controle próprio" in art4_pt and "futuras exposições como a leitura de sonhos" in art4_pt
    assert "tem chave própria" not in pt
    assert "Saber, Relacionar e Expressar são sinais internos" in art4_pt
    art11 = pt.split("## Artigo 11º")[1].split("## Artigo 12º")[0]
    assert "Adotamos dormência, descanso do ciclo" in art11 and "diretrizes de primeira classe" in art11
    assert "Oferecemos dormência" not in pt and "recursos de primeira classe" not in pt
    assert "Nem toda existência emulada precisa produzir o tempo todo." in art11
    assert "We adopt dormancy, cycle rest" in en and "first-class guidelines" in en


@pytest.mark.parametrize("lang,path", [("en", EN_MD), ("pt", PT_MD)])
def test_site_partial_matches_canonical_markdown(lang, path):
    partial = _read(TEMPLATES / "partials" / f"charter_text_{lang}.html")
    rendered = [html.unescape(p) for p in re.findall(r"<p[^>]*>(.*?)</p>", partial)]
    expected = [p for p in _md_paragraphs(path)]
    assert rendered == expected


# ---------------------------------------------------------------------------
# Documento Mestre e README
# ---------------------------------------------------------------------------

def test_master_document_section_and_history_row():
    master = _read(MASTER)
    assert "### 2.3. Carta de Responsabilidades Humanistas" in master
    assert master.index("### 2.2. Pulso de Fase") < master.index("### 2.3. Carta") < master.index("## 3. Governanca")
    assert "CARTA_DE_RESPONSABILIDADES_HUMANISTAS.md" in master
    assert "| Incorporacao da Carta de Responsabilidades Humanistas | 30/12/2026 |" in master
    assert "Freud" not in master.split("### 2.3.")[1].split("## 3.")[0]


def test_readme_charter_section():
    readme = _read(README)
    assert "## Humanist Responsibilities Charter" in readme
    assert readme.index("## Wellness position") < readme.index("## Humanist Responsibilities Charter") < readme.index("## Installation")
    assert "(docs/HUMANIST_RESPONSIBILITIES_CHARTER.md)" in readme
    assert "(docs/CARTA_DE_RESPONSABILIDADES_HUMANISTAS.md)" in readme
