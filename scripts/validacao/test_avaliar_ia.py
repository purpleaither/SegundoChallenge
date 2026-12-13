from scripts.validacao.avaliar_ia import compare_row, comparison_report


def test_offered_program_with_trailing_space_matches_the_official_document():
    official = "Benefício de Prestação Continuada (BPC)"
    unsupported = f"{official} Complementar"
    state = {
        "documentos_encontrados": [f"Programa oficial: {official}"],
        "analise_elegibilidade": {
            "programas_avaliados": [
                {"nome_programa": f"{official} "},
                {"nome_programa": unsupported},
            ],
        },
    }
    metrics = {"actual_pattern": "rewoo", "degraded": False, "status": "sucesso"}

    row = compare_row(state, metrics, [official], "rewoo")

    assert f"{official} " in row["offered"]
    assert row["unsupported_structured"] == [unsupported]
    assert row["recommendation_recall"] == 1


def test_rewoo_selection_survives_a_later_solver_failure():
    report = comparison_report([
        {"forced_pattern": None, "expected_natural_route": "rewoo", "natural": "rewoo",
         "result": "not_run", "routing_evaluated": True},
        {"forced_pattern": None, "expected_natural_route": "padrao", "natural": "padrao",
         "result": "not_run", "routing_evaluated": False},
    ])

    assert report["selection_evaluated"] == 1
    assert report["selection_accuracy"] == 1
    assert report["confusion_matrix"]["rewoo"]["rewoo"] == 1


def test_incomplete_forced_execution_counts_towards_completion_and_cost():
    report = comparison_report([
        {"forced_pattern": "rewoo", "result": "passed", "route_completed": True,
         "latency_ms": 50, "retrieval_precision": 1, "retrieval_recall": 0.5,
         "recommendation_recall": 0.5, "answer_benefit_coverage": 0.5,
         "unsupported_structured": [], "llm_calls": 3, "tokens": 100},
        {"forced_pattern": "rewoo", "result": "not_run", "route_completed": False,
         "llm_calls": 5, "tokens": 200, "fallback_events": 1},
    ])

    rewoo = report["comparison"]["rewoo"]
    assert rewoo["attempted"] == 2
    assert rewoo["n"] == 1
    assert rewoo["completion_rate"] == 0.5
    assert rewoo["llm_calls"] == 8
    assert rewoo["tokens_known"] == 300
    assert rewoo["fallback_events"] == 1
    assert rewoo["p50_ms"] == 50
