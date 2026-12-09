from __future__ import annotations

import csv
import hashlib
import io
import re
import unicodedata
from pathlib import Path
from typing import Any

from .fontes import MIN_SOURCE_DOCUMENTS, SOURCE_DOCUMENTS_PATH, read_source_documents
from .rag import DATASET_VERSION, SourceChunk, chunk_text, is_official_url


RAG_ROOT = Path(__file__).resolve().parent
CSV_PATH = RAG_ROOT.parent / "programas_sociais_legislacao_links_oficiais.csv"

# Notas normativas oficiais auxiliares (RIA02): usadas como âncora documental para
# regras transversais (CadÚnico e equiparação legal de TEA à pessoa com deficiência)
# sem alterar o catálogo dos 42 programas federais expostos na API.
NORMAS_AUXILIARES_OFICIAIS: dict[str, dict[str, str]] = {
    "cadunico": {
        "titulo": "Cadastro Único (CadÚnico) — Regras de inscrição e atualização cadastral",
        "normas": "Lei nº 8.742/1993 (LOAS, arts. 6º-F e 21-B); Decreto nº 11.016/2022",
        "url": "https://www2.camara.leg.br/legin/fed/decret/2022/decreto-11016-29-marco-2022-792440-normaatualizada-pe.html",
        "resumo": (
            "O Cadastro Único (CadÚnico) é a porta de entrada para programas sociais federais "
            "(LOAS, art. 6º-F; Decreto nº 11.016/2022). A inscrição e a atualização são gratuitas e "
            "feitas no CRAS ou posto do CadÚnico do município. Os dados cadastrais devem ser "
            "atualizados no máximo a cada 24 meses e sempre que houver mudança na composição "
            "familiar (entrada ou saída de moradores), na renda, no endereço ou na escola das "
            "crianças/adolescentes. Cadastro desatualizado há mais de 24 meses ou com composição "
            "familiar incorreta pode impedir a concessão ou causar bloqueio/suspensão de benefícios "
            "(como o BPC, nos termos do art. 21-B da LOAS, e o Auxílio Gás/Gás do Povo, nos termos "
            "da Lei nº 15.348/2026)."
        ),
    },
    "tea_pcd": {
        "titulo": "Pessoa com Transtorno do Espectro Autista (TEA) — Enquadramento legal como Pessoa com Deficiência",
        "normas": "Lei nº 12.764/2012 (art. 1º, § 2º); Lei nº 8.742/1993 (LOAS, art. 20, §§ 2º e 6º)",
        "url": "https://www2.camara.leg.br/legin/fed/lei/2012/lei-12764-27-dezembro-2012-774838-normaatualizada-pl.html",
        "resumo": (
            "Pela Lei nº 12.764/2012 (art. 1º, § 2º), a pessoa com Transtorno do Espectro Autista "
            "(TEA) é considerada pessoa com deficiência para todos os efeitos legais. Para o BPC, "
            "além do critério de renda familiar, a concessão depende da avaliação biopsicossocial "
            "(avaliação médica e avaliação social) realizada pelo INSS (LOAS, art. 20, §§ 2º e 6º)."
        ),
    },
}

# Regras de escopo normativo para leis-guarda-chuva compartilhadas por múltiplos programas no CSV,
# evitando que chunks de um programa (ex.: BPC na LOAS) contaminem o ranking de outros (ex.: PETI/Criança Feliz).
_FILTRO_LEI_COMPARTILHADA: dict[str, dict[str, tuple[str, ...]]] = {
    "lei-8742-7-dezembro-1993": {
        "beneficio-de-prestacao-continuada-bpc": (
            r"art\.\s*6[ºo]-f",
            r"cad[uú]nico|cadastro\s+[uú]nico",
            r"art\.\s*20\b|art\.\s*20-[a-z]|art\.\s*21\b|art\.\s*21-[a-z]",
            r"benef[ií]cio\s+de\s+presta[çc][ãa]o\s+continuada",
            r"impedimento\s+de\s+longo\s+prazo|avalia[çc][ãa]o\s+m[eé]dica|miserabilidade",
        ),
        "programa-de-erradicacao-do-trabalho-infantil-peti": (
            r"art\.\s*24-c\b|trabalho\s+infantil|\bpeti\b",
        ),
        "servico-de-convivencia-e-fortalecimento-de-vinculos-scfv": (
            r"fortalecimento\s+de\s+v[íi]nculos|conviv[êe]ncia\s+familiar|art\.\s*23\b|art\.\s*24-a\b",
        ),
        # A LOAS não cita Criança Feliz / Primeira Infância no SUAS (reordenado por resoluções CNAS/Lei 13.257/2016).
        "primeira-infancia-no-suas-crianca-feliz": (),
    },
    "lei-12512-14-outubro-2011": {
        "bolsa-verde": (
            r"conserva[çc][ãa]o\s+ambiental|cap[íi]tulo\s+i\b|art\.\s*[1-8][ºo]?\b|servi[çc]os\s+ambientais",
        ),
        "fomento-as-atividades-produtivas-rurais": (
            r"fomento\s+[àa]s\s+atividades\s+produtivas\s+rurais|cap[íi]tulo\s+ii\b|art\.\s*(?:9[ºo]?|1[0-5])\b",
        ),
    },
}
REQUIRED_COLUMNS = {
    "programa",
    "esfera",
    "categoria",
    "descricao_categoria",
    "tipo_beneficio",
    "descricao_publico_alvo",
    "criterios_elegibilidade_resumidos",
    "orgao_responsavel",
    "status_criterio",
    "fonte_documental",
    "pagina_fonte_pdf",
    "url_fonte",
    "data_documento",
    "nome_atual_encontrado_2026",
    "legislacao_base",
    "regulamentacao_principal",
    "atualizacao_normativa_recente",
    "tipo_referencia_legislativa",
    "observacoes_validacao",
    "observacoes_legislacao",
    "url_fonte_legislacao",
    "data_pesquisa_legislacao",
}


def slug(text: str) -> str:
    normalized = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", normalized.lower()).strip("-")[:60]


def read_programs(path: Path = CSV_PATH) -> list[dict[str, str]]:
    raw = path.read_bytes()
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("latin-1")

    reader = csv.DictReader(io.StringIO(text, newline=""))
    columns = {column.strip() for column in reader.fieldnames or []}
    missing_columns = REQUIRED_COLUMNS - columns
    if missing_columns:
        raise ValueError(
            "O CSV não contém as colunas obrigatórias: "
            + ", ".join(sorted(missing_columns))
        )

    programs: list[dict[str, str]] = []
    seen_ids: set[str] = set()
    for row_number, raw_row in enumerate(reader, start=2):
        if None in raw_row or any(
            value is not None and not isinstance(value, str)
            for value in raw_row.values()
        ):
            raise ValueError(f"A linha {row_number} tem uma quantidade inválida de colunas.")
        if not any((value or "").strip() for value in raw_row.values()):
            continue
        row = {
            (key or "").strip(): (value or "").strip()
            for key, value in raw_row.items()
            if key is not None
        }
        name = row.get("programa", "")
        if not name:
            raise ValueError(f"O programa na linha {row_number} não tem nome.")
        program_id = slug(name)
        if not program_id or program_id in seen_ids:
            raise ValueError(f"Nome de programa vazio ou duplicado na linha {row_number}.")
        seen_ids.add(program_id)

        for field in (
            "esfera",
            "categoria",
            "descricao_categoria",
            "tipo_beneficio",
            "orgao_responsavel",
            "status_criterio",
            "fonte_documental",
        ):
            if not row.get(field):
                raise ValueError(f"O campo '{field}' está vazio na linha {row_number}.")
        if not is_official_url(row["url_fonte"]):
            raise ValueError(
                f"A fonte principal do programa '{name}' precisa usar HTTPS em domínio oficial."
            )
        legal_url = row.get("url_fonte_legislacao", "")
        if legal_url and not is_official_url(legal_url):
            raise ValueError(
                f"A fonte legislativa do programa '{name}' precisa usar HTTPS em domínio oficial."
            )
        programs.append(row)

    if not programs:
        raise ValueError("O CSV não contém programas para indexar.")
    return programs


def program_as_api_record(row: dict[str, str]) -> dict[str, Any]:
    criteria = row["criterios_elegibilidade_resumidos"]
    return {
        "id": slug(row["programa"]),
        "agency_id": row["orgao_responsavel"],
        "name": row["programa"],
        "current_name": row["nome_atual_encontrado_2026"],
        "summary": row["descricao_categoria"],
        "category": row["categoria"],
        "benefit_type": row["tipo_beneficio"],
        "audience": row["descricao_publico_alvo"],
        "criteria": [criteria] if criteria else [],
        "criteria_status": row["status_criterio"],
        "source_title": row["fonte_documental"],
        "source_page": row["pagina_fonte_pdf"],
        "source_url": row["url_fonte"],
        "legislation_base": row["legislacao_base"],
        "regulation": row["regulamentacao_principal"],
        "recent_update": row["atualizacao_normativa_recente"],
        "legislation_reference_type": row["tipo_referencia_legislativa"],
        "validation_notes": row["observacoes_validacao"],
        "legislation_notes": row["observacoes_legislacao"],
        "legislation_url": row["url_fonte_legislacao"],
        "research_date": row["data_pesquisa_legislacao"],
        "source_date": row["data_documento"],
        "scope": row["esfera"],
    }


def render_program_document(row: dict[str, str]) -> str:
    name = row["programa"]
    current_name = row["nome_atual_encontrado_2026"]
    return f"""# {name}

## Sobre o programa
Nome atual indicado na planilha: {current_name or "Não informado"}
Abrangência: {row["esfera"]}
Categoria: {row["categoria"]}
Descrição: {row["descricao_categoria"]}
Tipo de benefício: {row["tipo_beneficio"]}
Órgão responsável: {row["orgao_responsavel"]}

## Público e critérios
Público-alvo: {row["descricao_publico_alvo"] or "Não especificado no documento de origem."}
Critérios: {row["criterios_elegibilidade_resumidos"] or "Não especificados no documento de origem."}
Status dos critérios no documento: {row["status_criterio"]}

## Legislação
Legislação base: {row["legislacao_base"] or "Não informada"}
Regulamentação principal: {row["regulamentacao_principal"] or "Não informada"}
Atualização normativa recente: {row["atualizacao_normativa_recente"] or "Não informada"}
Tipo de referência legislativa: {row["tipo_referencia_legislativa"] or "Não informado"}
Critérios previstos na legislação oficial: {row.get("criterios_legais_curados") or "Não detalhados nesta ficha."}
Observações: {row["observacoes_legislacao"] or "Nenhuma observação informada."}
Observações de validação: {row["observacoes_validacao"] or "Nenhuma observação informada."}

## Fontes
Documento de origem: {row["fonte_documental"]}
Página: {row["pagina_fonte_pdf"] or "Não informada"}
Data do documento: {row["data_documento"] or "Não informada"}
URL da fonte principal: {row["url_fonte"]}
URL da legislação: {row["url_fonte_legislacao"] or "Não informada"}
Data da pesquisa legislativa: {row["data_pesquisa_legislacao"] or "Não informada"}
"""


def build_program_chunks(rows: list[dict[str, str]]) -> list[SourceChunk]:
    chunks: list[SourceChunk] = []
    for row in rows:
        program_id = slug(row["programa"])
        metadata = {
            "dataset_version": DATASET_VERSION,
            "program_id": program_id,
            "program_name": row["programa"],
            "current_name": row["nome_atual_encontrado_2026"],
            "agency_id": row["orgao_responsavel"],
            "summary": row["descricao_categoria"],
            "benefit_type": row["tipo_beneficio"],
            "audience": row["descricao_publico_alvo"],
            "criteria": row["criterios_elegibilidade_resumidos"],
            "curated_legal_criteria": row.get("criterios_legais_curados", ""),
            "legislation_base": row["legislacao_base"],
            "regulation": row["regulamentacao_principal"],
            "recent_update": row["atualizacao_normativa_recente"],
            "legislation_notes": row["observacoes_legislacao"],
            "title": row["fonte_documental"],
            "url": row["url_fonte"],
            "legislation_url": row["url_fonte_legislacao"],
            "source_page": row["pagina_fonte_pdf"],
            "source_date": row["data_documento"],
            "researched_at": row["data_pesquisa_legislacao"],
            "criteria_status": row["status_criterio"],
            "legislation_reference_type": row["tipo_referencia_legislativa"],
            "validation_notes": row["observacoes_validacao"],
            "region": "DF",
            "jurisdiction": row["esfera"],
        }
        document = render_program_document(row)
        title = document.splitlines()[0].removeprefix("# ").strip()
        for section in re.split(r"\n## ", document)[1:]:
            section_name, content = section.split("\n", 1)
            section_text = f"{title} - {section_name}\n{content.strip()}"
            for index, chunk in enumerate(chunk_text(section_text)):
                chunks.append(
                    SourceChunk(
                        id=f"{program_id}-{slug(section_name)}-{index:03d}",
                        text=chunk,
                        metadata={**metadata, "section": section_name},
                    )
                )
    return chunks


def _resolver_padroes_lei_compartilhada(url: str, program_id: str) -> tuple[str, ...] | None:
    """Retorna regexes de escopo quando a URL pertence a uma lei-guarda-chuva compartilhada."""
    url_norm = url.casefold()
    for chave_url, mapa_progs in _FILTRO_LEI_COMPARTILHADA.items():
        if chave_url in url_norm:
            return mapa_progs.get(program_id)
    return None


def _filtrar_chunks_lei_compartilhada(
    raw_chunks: list[str],
    url: str,
    program_id: str,
    eh_primeiro_da_url: bool,
) -> list[str]:
    """Segmenta chunks de leis compartilhadas para evitar contaminação cruzada entre programas."""
    padroes = _resolver_padroes_lei_compartilhada(url, program_id)
    if padroes is None:
        return raw_chunks
    if not padroes:
        return []
    compilados = [re.compile(p, re.IGNORECASE) for p in padroes]
    selecionados = [c for c in raw_chunks if any(r.search(c) for r in compilados)]
    if selecionados:
        return selecionados
    # Em textos sintéticos de testes unitários que não trazem os artigos reais da LOAS/12.512,
    # mantém os chunks apenas no primeiro programa da URL para preservar cobertura sem duplicar.
    return raw_chunks if eh_primeiro_da_url else []


def build_official_source_chunks(
    rows: list[dict[str, str]],
    source_dir: Path = SOURCE_DOCUMENTS_PATH,
) -> list[SourceChunk]:
    rows_by_url: dict[str, list[dict[str, str]]] = {}
    for row in rows:
        url = row.get("url_fonte_legislacao", "").strip()
        if url:
            rows_by_url.setdefault(url, []).append(row)

    documents = [
        document
        for document in read_source_documents(source_dir)
        if document.url in rows_by_url
    ]
    if len(documents) < MIN_SOURCE_DOCUMENTS:
        raise ValueError(
            f"Foram encontrados {len(documents)} documentos-fonte oficiais; "
            f"são necessários pelo menos {MIN_SOURCE_DOCUMENTS}."
        )

    chunks: list[SourceChunk] = []
    for document in documents:
        document_hash = hashlib.sha256(document.url.encode("utf-8")).hexdigest()[:16]
        raw_doc_chunks = chunk_text(document.text)
        linked_rows = rows_by_url[document.url]
        for row_idx, row in enumerate(linked_rows):
            program_id = slug(row["programa"])
            scoped_chunks = _filtrar_chunks_lei_compartilhada(
                raw_doc_chunks,
                document.url,
                program_id,
                eh_primeiro_da_url=(row_idx == 0),
            )
            if not scoped_chunks:
                continue
            prefix = f"{row['programa']} ({document.title}) — "
            metadata = {
                "dataset_version": DATASET_VERSION,
                "program_id": program_id,
                "program_name": row["programa"],
                "current_name": row["nome_atual_encontrado_2026"],
                "agency_id": row["orgao_responsavel"],
                "summary": row["descricao_categoria"],
                "benefit_type": row["tipo_beneficio"],
                "audience": row["descricao_publico_alvo"],
                "criteria": row["criterios_elegibilidade_resumidos"],
                "curated_legal_criteria": row.get("criterios_legais_curados", ""),
                "legislation_base": row["legislacao_base"],
                "regulation": row["regulamentacao_principal"],
                "recent_update": row["atualizacao_normativa_recente"],
                "legislation_notes": row["observacoes_legislacao"],
                "title": document.title,
                "url": document.url,
                "legislation_url": document.url,
                "source_page": "",
                "source_date": "",
                "researched_at": document.retrieved_at,
                "criteria_status": row["status_criterio"],
                "legislation_reference_type": row["tipo_referencia_legislativa"],
                "validation_notes": row["observacoes_validacao"],
                "region": "DF",
                "jurisdiction": row["esfera"],
                "section": "Texto integral da legislação",
                "source_kind": "legislation",
            }
            for index, chunk in enumerate(scoped_chunks):
                chunks.append(
                    SourceChunk(
                        id=f"legislation-{document_hash}-{program_id}-{index:03d}",
                        text=f"{prefix}{chunk}",
                        metadata=metadata,
                    )
                )
    return chunks
