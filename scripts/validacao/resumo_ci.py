"""Write a readable Actions summary without uploading model responses or credentials."""
import argparse
import json
import os
from pathlib import Path
import xml.etree.ElementTree as ET


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("suite")
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    folder = args.directory
    lines = [f"## {args.suite}", ""]
    for name in ("report.json", "results.json", "checks.json", "ragas-status.json", "ragas-progress.json"):
        path = folder / name
        if not path.exists():
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        for key in ("status", "reason", "planned", "counts", "selection_accuracy", "selection_evaluated", "baseline_alerts"):
            if key in data:
                lines.append(f"- {key} — {data[key]}")
        if "comparison" in data:
            lines += ["", "| Padrão | Avaliados | Tentativas | Conclusão | P50 ms | P95 ms | Precisão documental | Recall documental | Cobertura | Tokens conhecidos | Chamadas | Revisões | Fallbacks |",
                      "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
            for pattern, row in data["comparison"].items():
                keys = ("n", "attempted", "completion_rate", "p50_ms", "p95_ms", "retrieval_precision",
                        "retrieval_recall", "answer_benefit_coverage", "tokens_known", "llm_calls",
                        "reflexion_iterations", "fallback_events")
                lines.append("| " + " | ".join([pattern, *(str(row.get(key, "—")) for key in keys)]) + " |")
            lines += ["", "**Matriz de confusão** · linhas esperadas, colunas previstas", "",
                      "| Esperado | Padrão | ReWOO | Reflexion | Outro |", "|---|---:|---:|---:|---:|"]
            for pattern, row in data["confusion_matrix"].items():
                lines.append("| " + " | ".join([pattern, *(str(count) for count in row.values())]) + " |")
        if name == "ragas-progress.json":
            lines += ["", f"**RAGAS** · {data['samples_available']} amostras disponíveis, juiz {data['judge']}",
                      "", "| Métrica | Média | Avaliadas | Erros |", "|---|---:|---:|---:|"]
            for metric, row in data["metrics"].items():
                mean = "—" if row["mean"] is None else f"{row['mean']:.4f}"
                lines.append(f"| {metric} | {mean} | {row['evaluated']} | {row['errors']} |")
            if data["http_errors"]:
                lines.append(f"\nErros HTTP do juiz — {data['http_errors']}")
        lines.append("")
    for path in sorted(folder.glob("*.xml")):
        root = ET.parse(path).getroot()
        cases = list(root.iter("testcase"))
        skips = sum(case.find("skipped") is not None for case in cases)
        errors = sum(case.find("failure") is not None or case.find("error") is not None for case in cases)
        lines.append(f"- {path.stem} — {len(cases) - skips - errors} aprovados, {errors} reprovados, {skips} não executados.")
    for path in sorted(folder.glob("*.exit")):
        lines.append(f"- {path.stem} — código {path.read_text().strip()}.")
    if len(lines) == 2:
        lines += ["Nenhum relatório concluído. Consulte a falha de infraestrutura nos logs."]
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
        summary.write("\n".join(lines) + "\n")


if __name__ == "__main__":
    main()
