"""Restore a validated cache of official corpus embeddings; never indexes user data."""
from pathlib import Path
import importlib.util
import json
import sys
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'Dados-RAG'))
from RAG.dataset import read_programs, build_program_chunks, build_official_source_chunks
from RAG.rag import KnowledgeBase, VECTOR_DB_PATH

MODEL_DIGEST = 'sha256:daec91ffb5dd0c27411bd71f29932917c49cf529a641d0168496c3a501e3062c'
spec = importlib.util.spec_from_file_location('bootstrap', ROOT / 'Back-end/bootstrap.py')
bootstrap = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bootstrap)

rows = read_programs()
chunks = build_program_chunks(rows) + build_official_source_chunks(rows)
with np.load(Path(__file__).parent / 'cache/official-embeddings.npz', allow_pickle=False) as cache:
    if str(cache['corpus_fingerprint']) != bootstrap.corpus_fingerprint():
        raise RuntimeError('O corpus ou o código RAG mudou. Regenere o cache de embeddings antes de publicar.')
    if str(cache['model_digest']) != MODEL_DIGEST:
        raise RuntimeError('Cache incompatível com o modelo bge-m3 fixado.')
    expected = {chunk.id: chunk for chunk in chunks}
    if set(cache['ids'].tolist()) != set(expected) or len(cache['ids']) != len(chunks):
        raise RuntimeError('O cache não corresponde a todos os trechos oficiais.')
    ordered = []
    for item_id, document, metadata in zip(cache['ids'], cache['documents'], cache['metadatas'], strict=True):
        chunk = expected[str(item_id)]
        if document != chunk.text or json.loads(str(metadata)) != chunk.metadata:
            raise RuntimeError('Texto ou metadados do cache não correspondem ao corpus atual.')
        ordered.append(chunk)
    embeddings = cache['embeddings']
    if embeddings.shape != (len(chunks), 1024) or not np.isfinite(embeddings).all():
        raise RuntimeError('Dimensões ou valores inválidos nos embeddings bge-m3.')
    kb = KnowledgeBase()
    try:
        kb.replace(ordered, embeddings.tolist())
    finally:
        kb.close()
VECTOR_DB_PATH.mkdir(parents=True, exist_ok=True)
(VECTOR_DB_PATH / '.guia-corpus-sha256').write_text(bootstrap.corpus_fingerprint())
print(f'Índice completo restaurado: {len(chunks)} trechos oficiais bge-m3.', flush=True)
