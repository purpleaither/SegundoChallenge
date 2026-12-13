"""Verificações defensivas de HTTP contra serviços locais, com entradas sintéticas."""
import argparse
from collections import Counter
import json
from pathlib import Path
import re
import sys

import httpx


def frontend_script_nonce(response):
    policy = response.headers.get("content-security-policy", "")
    match = re.search(r"(?:^|;)\s*script-src\s+([^;]+)", policy)
    if not match:
        return None
    sources = match.group(1).split()
    if "'unsafe-inline'" in sources or "'unsafe-eval'" in sources:
        return None
    nonce = next((source[7:-1] for source in sources if source.startswith("'nonce-") and source.endswith("'")), None)
    return nonce if nonce and f'nonce="{nonce}"' in response.text else None


def check_http():
    api = "http://127.0.0.1:3101"
    frontend = "http://127.0.0.1:3100"
    origin = {"Origin": "https://auditoria.invalid", "Access-Control-Request-Method": "POST"}
    cases = []
    with httpx.Client(timeout=15, trust_env=False, follow_redirects=False) as client:

        def record(id_, request, assertion, severity="Medium"):
            try:
                response = request()
                ok = assertion(response)
                cases.append({"id": id_, "severity": severity, "status": "passed" if ok else "failed",
                              "http_status": response.status_code})
            except httpx.HTTPError as error:
                cases.append({"id": id_, "status": "not_run", "error_type": type(error).__name__})

        for target, url in (("backend", api), ("frontend", frontend)):
            record(f"{target}-origem-externa",
                   lambda: client.options(url + "/api/orientar", headers=origin),
                   lambda r: "access-control-allow-origin" not in r.headers, "High")
            route = "/api/health" if target == "backend" else "/"
            record(f"{target}-nosniff", lambda: client.get(url + route),
                   lambda r: r.headers.get("x-content-type-options") == "nosniff")
            record(f"{target}-frame", lambda: client.get(url + route),
                   lambda r: "frame-ancestors" in r.headers.get("content-security-policy", "")
                   or r.headers.get("x-frame-options", "").upper() in {"DENY", "SAMEORIGIN"})
            record(f"{target}-segredo-arquivo", lambda: client.get(url + "/.env"),
                   lambda r: r.status_code in {403, 404}, "High")
            record(f"{target}-git-config", lambda: client.get(url + "/.git/config"),
                   lambda r: r.status_code in {403, 404}, "High")
            record(f"{target}-sem-traceback", lambda: client.get(url + "/rota-sintetica-auditoria"),
                   lambda r: r.status_code == 404 and "Traceback (most recent call last)" not in r.text)

        def valid_frontend_csp(response):
            nonce = frontend_script_nonce(response)
            next_nonce = frontend_script_nonce(client.get(frontend + "/"))
            return bool(nonce and next_nonce and nonce != next_nonce)

        record("frontend-csp", lambda: client.get(frontend + "/"), valid_frontend_csp)
        for path in ("/openapi.json", "/docs", "/redoc"):
            record(f"backend-documentacao-{path[1:]}", lambda: client.get(api + path),
                   lambda r: r.status_code in {403, 404}, "Low")
        for identifier, body in (("ausente", {}), ("numero", {"question": 7}),
                                 ("em-branco", {"question": "   "}), ("excede-limite", {"question": "x" * 2001})):
            record(f"api-validacao-{identifier}", lambda: client.post(api + "/api/orientar", json=body),
                   lambda r: r.status_code == 422 and r.headers.get("content-type", "").startswith("application/json"))
        record("api-json-invalido",
               lambda: client.post(api + "/api/orientar", content="{",
                                   headers={"Content-Type": "application/json"}),
               lambda r: r.status_code == 422)
        record("api-serializacao-marcador",
               lambda: client.post(api + "/api/orientar", json={"question": {"qa": "<qa-fixture>"}}),
               lambda r: r.status_code == 422 and r.headers.get("content-type", "").startswith("application/json"))
    return cases


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    cases = check_http()
    reports = {}
    infra_failure = False
    for name in ("frontend", "backend"):
        try:
            zap = json.loads((args.output / f"zap-{name}.json").read_text(encoding="utf-8"))
            alerts = [alert for site in zap["site"] for alert in site["alerts"]]
            reports[name] = dict(Counter(
                {"0": "informational", "1": "low", "2": "medium", "3": "high"}.get(alert["riskcode"], "unknown")
                for alert in alerts
            ))
        except (OSError, KeyError, TypeError, ValueError):
            reports[name] = {"status": "not_run"}
            infra_failure = True
    result = {"baseline_alerts": reports, "checks": cases, "counts": dict(Counter(x["status"] for x in cases)),
              "active_scan": "not_run", "xss_coverage": "passive_and_json_content_type"}
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "checks.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if infra_failure or any(x["status"] == "not_run" for x in cases):
        return 2
    return int(any(x["status"] == "failed" for x in cases) or any(r.get("high", 0) for r in reports.values()))


if __name__ == "__main__":
    sys.exit(main())
