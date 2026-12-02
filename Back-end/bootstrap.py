"""Prepare the current RAG index once, rebuilding only after corpus/code changes."""
from __future__ import annotations

import hashlib
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'Dados-RAG'))

from observabilidade import (
    configure_logging,
    correlation_scope,
    log_event,
    sanitizar_mensagem_erro,
)
from RAG.rag import DATASET_VERSION, VECTOR_DB_PATH, KnowledgeBase


def corpus_fingerprint() -> str:
    digest = hashlib.sha256(DATASET_VERSION.encode())
    folder = ROOT / 'Dados-RAG'
    paths = [folder / 'programas_sociais_legislacao_links_oficiais.csv']
    paths += [folder / 'RAG' / name for name in ['dataset.py', 'rag.py', 'fontes.py', 'ingestao.py']]
    paths += sorted((folder / 'RAG/fontes').glob('*.md'))
    for path in paths:
        digest.update(str(path.relative_to(folder)).encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def ensure_index() -> None:
    configure_logging(service='guia-backend')
    start = time.perf_counter()
    with correlation_scope(source='bootstrap'):
        marker = VECTOR_DB_PATH / '.guia-corpus-sha256'
        fingerprint = corpus_fingerprint()
        fp_prefix = fingerprint[:12]
        chunks_count = 0
        try:
            kb = KnowledgeBase()
            try:
                chunks_count = kb._collection.count()
                ready = chunks_count > 0 and marker.exists() and marker.read_text().strip() == fingerprint
            finally:
                kb.close()
            if ready:
                log_event(
                    'application',
                    'rag_bootstrap',
                    component='Back-end.bootstrap',
                    corpus_fingerprint_prefix=fp_prefix,
                    already_ready=True,
                    reindexed=False,
                    chunks_count=chunks_count,
                    duration_ms=round((time.perf_counter() - start) * 1000.0, 2),
                    status='ready',
                )
                print('Índice RAG atual pronto.', flush=True)
                return
            subprocess.run([sys.executable, str(ROOT / 'Dados-RAG/RAG/ingestao.py')], cwd=ROOT, check=True)
            marker.write_text(fingerprint)
            kb_after = KnowledgeBase()
            try:
                chunks_count = kb_after._collection.count()
            finally:
                kb_after.close()
            log_event(
                'application',
                'rag_bootstrap',
                component='Back-end.bootstrap',
                corpus_fingerprint_prefix=fp_prefix,
                already_ready=False,
                reindexed=True,
                chunks_count=chunks_count,
                duration_ms=round((time.perf_counter() - start) * 1000.0, 2),
                status='reindexed',
            )
        except Exception as exc:
            log_event(
                'error',
                'rag_bootstrap_error',
                component='Back-end.bootstrap',
                level='ERROR',
                error_type=type(exc).__name__,
                error_category='rag_unavailable',
                message_sanitized=sanitizar_mensagem_erro(exc),
            )
            raise


if __name__ == '__main__':
    ensure_index()
