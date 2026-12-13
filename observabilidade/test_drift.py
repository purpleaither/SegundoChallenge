"""Drift regression using the real log aggregator and isolated synthetic evidence."""
import json
import tempfile
import unittest
from pathlib import Path
from observabilidade.drift import compare_summaries, compare_sources, reindex_approved, source_manifest, version_manifest
from observabilidade.metrics_aggregator import aggregate_logs


class DriftTests(unittest.TestCase):
    def summary(self, path, *, count=40, shifted=False):
        path.mkdir()
        events = []
        access = []
        for i in range(count):
            pattern = ("rewoo" if i < 32 else "padrao") if shifted else ("rewoo" if i < 8 else "padrao")
            bad = shifted and i < 12
            events.append(dict(event="pipeline_execution", total_ms=1800 if shifted else 1000,
                               execution_pattern=pattern, initial_pattern=pattern,
                               status_api="sucesso_degradado" if bad else "sucesso",
                               degraded_mode=bad, nodes=[]))
            events.append(dict(event="rag_retrieval", engine="chromadb_local_fallback" if bad else "ollama_bge_m3",
                               total_ms=100, programs_returned_count=0 if bad else 2, zero_hit=bad))
            access.append(dict(direction="outbound", provider="test", model="test", tier="test",
                               success=not bad, latency_ms=100))
        for channel, records in (("performance", events), ("access", access)):
            (path / (channel + ".jsonl")).write_text(
                "\n".join(json.dumps(dict(row, channel=channel, timestamp="2026-12-12T12:00:00Z")) for row in records),
                encoding="utf-8")
        summary = aggregate_logs(path)
        summary["quality"] = {"protocol": "fixture-v1", **{
            key: {"score": .70 if shifted else .95, "samples": count}
            for key in ("context_precision", "context_recall", "faithfulness")
        }}
        return summary

    def test_stable_drift_and_insufficient_sample(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            baseline = self.summary(root / "baseline")
            stable = self.summary(root / "stable")
            shifted = self.summary(root / "shifted", shifted=True)
            small = self.summary(root / "small", count=5, shifted=True)
            self.assertEqual(compare_summaries(baseline, stable)["status"], "stable")
            result = compare_summaries(baseline, shifted)
            self.assertEqual(result["status"], "alert")
            self.assertEqual({x["metric"] for x in result["alerts"]}, {
                "degraded_rate_pct", "rag_zero_hit_rate_pct", "rag_fallback_rate_pct",
                "outbound_error_rate_pct", "e2e_p95_ms", "pattern_distribution",
                "context_precision", "context_recall", "faithfulness"})
            self.assertEqual({x["category"] for x in result["alerts"]},
                             {"operacional", "distribuicao", "qualidade"})
            self.assertEqual(compare_summaries(baseline, small)["status"], "insufficient_data")
            print(json.dumps({"stable": compare_summaries(baseline, stable), "shifted": result,
                              "insufficient": compare_summaries(baseline, small)}, ensure_ascii=False))

    def test_document_manifest_detects_add_change_remove_and_ignores_reports(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "base").mkdir()
            (root / "base" / "programa.md").write_text("regra A", encoding="utf-8")
            (root / "revogado.csv").write_text("regra antiga", encoding="utf-8")
            original = source_manifest(root)
            self.assertFalse(compare_sources(original, source_manifest(root))["review_required"])
            (root / "base" / "programa.md").write_text("regra B", encoding="utf-8")
            (root / "revogado.csv").unlink()
            (root / "nova-fonte.txt").write_text("regra C", encoding="utf-8")
            (root / "avaliacao").mkdir()
            (root / "avaliacao" / "report.md").write_text("resultado", encoding="utf-8")
            diff = compare_sources(original, source_manifest(root))
            self.assertEqual(diff, {"review_required": True, "changed": ["base/programa.md"],
                                    "removed": ["revogado.csv"], "added": ["nova-fonte.txt"]})
            print(json.dumps(diff, ensure_ascii=False))

    def test_quality_small_variation_and_incompatible_protocol(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            baseline = self.summary(root / "baseline")
            current = self.summary(root / "current")
            current["quality"]["context_recall"]["score"] = .89
            self.assertEqual(compare_summaries(baseline, current)["alerts"], [])
            current["quality"]["protocol"] = "outro-juiz"
            result = compare_summaries(baseline, current)
            self.assertEqual(result["status"], "insufficient_data")
            self.assertIn("context_recall", result["insufficient_data"])

    def test_approved_reindex_then_reevaluate_in_disposable_path(self):
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Dados-RAG"))
        from RAG.dataset import SourceChunk
        from RAG.rag import KnowledgeBase

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            baseline = source_manifest(root)
            (root / "policy.txt").write_text("Regra sintética A", encoding="utf-8")
            models = {"embedding": "vetor-sintetico-v1", "judge": "asserção-sintetica-v1"}
            version = version_manifest(source_manifest(root), models)
            paths = []

            def build(path):
                paths.append(path)
                kb = KnowledgeBase(path)
                try:
                    kb.replace([SourceChunk("policy", "Regra sintética A", {"program_id": "fixture"})], [[1.0, 0.0]])
                finally:
                    kb.close()

            def evaluate(path):
                kb = KnowledgeBase(path)
                try:
                    return {"chunks": kb._collection.count()}
                finally:
                    kb.close()

            with self.assertRaises(PermissionError):
                reindex_approved(root, baseline, {"review_id": "QA-42", "knowledge_base_sha256": "outro"}, models, build, evaluate)
            self.assertEqual(paths, [])
            result = reindex_approved(root, baseline, {"review_id": "QA-42", **version}, models, build, evaluate)
            self.assertEqual(result["version"], version)
            self.assertEqual(result["reevaluation"], {"chunks": 1})
            self.assertFalse(paths[0].exists())
            print(json.dumps(result, ensure_ascii=False))

    def test_missing_metrics_do_not_become_success(self):
        self.assertEqual(compare_summaries({}, {})["status"], "insufficient_data")


if __name__ == "__main__":
    unittest.main()
