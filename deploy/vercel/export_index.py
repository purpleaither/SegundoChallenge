"""Export only embeddings whose texts match every current official corpus chunk.

Run ingestao.py with bge-m3 first, then:
python deploy/vercel/export_index.py Dados-RAG/vetor-v3 /path/to/bge-m3/latest
"""
from pathlib import Path
import importlib.util
import json
import os
import shutil
import sys
import tempfile

os.environ['ANONYMIZED_TELEMETRY'] = 'False'
import chromadb
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'Dados-RAG'))
from RAG.dataset import read_programs, build_program_chunks, build_official_source_chunks

MODEL_DIGEST = 'sha256:daec91ffb5dd0c27411bd71f29932917c49cf529a641d0168496c3a501e3062c'
source = Path(sys.argv[1])
manifest = json.loads(Path(sys.argv[2]).read_text())
if not any(layer['digest'] == MODEL_DIGEST and layer['mediaType'] == 'application/vnd.ollama.image.model'
           for layer in manifest['layers']):
    raise RuntimeError('O manifesto não corresponde ao modelo bge-m3 fixado.')

spec = importlib.util.spec_from_file_location('bootstrap', ROOT / 'Back-end/bootstrap.py')
bootstrap = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bootstrap)
rows = read_programs()
chunks = build_program_chunks(rows) + build_official_source_chunks(rows)
expected = {chunk.id: chunk for chunk in chunks}

# Trabalha em cópia para não abrir/modificar o banco usado pela aplicação local.
# Execute com a API local parada para obter um snapshot consistente do SQLite.
with tempfile.TemporaryDirectory() as tmp:
    copied = Path(tmp) / 'index'
    shutil.copytree(source, copied)
    client = chromadb.PersistentClient(path=str(copied))
    data = client.get_collection('fontes_oficiais_df').get(include=['documents', 'embeddings'])
    if len(data['ids']) != len(chunks) or set(data['ids']) != set(expected):
        raise RuntimeError('O índice não contém exatamente os trechos atuais.')
    if not all(expected[item_id].text == text for item_id, text in zip(data['ids'], data['documents'], strict=True)):
        raise RuntimeError('O índice contém textos diferentes do corpus atual.')
    if data['embeddings'].shape != (len(chunks), 1024) or not np.isfinite(data['embeddings']).all():
        raise RuntimeError('Embeddings incompatíveis com bge-m3.')
    output = Path(__file__).parent / 'cache/official-embeddings.npz'
    output.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(output,
        ids=np.asarray(data['ids']), documents=np.asarray(data['documents']),
        metadatas=np.asarray([json.dumps(expected[item_id].metadata, ensure_ascii=False, sort_keys=True)
                              for item_id in data['ids']]),
        embeddings=data['embeddings'].astype(np.float32),
        corpus_fingerprint=np.asarray(bootstrap.corpus_fingerprint()), model_digest=np.asarray(MODEL_DIGEST))
    print(f'Cache oficial exportado: {len(chunks)} trechos; {output.stat().st_size} bytes.')
