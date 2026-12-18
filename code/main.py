"""Entry point: deterministic campaign-plan agent (no LLM calls).

Usage (from repository root):
    python code/main.py [--requests scored|samples] [--out PATH] [--offline]

Default run generates ``output.csv`` at the repository root for the 500 scored
requests, writes one trace JSON per case under ``code/traces/``, writes the
offline-cache manifest under ``code/cache/``, and fails loudly (exit 1) if the
C10 validator rejects any row. Generation is fully deterministic (Decimal
money math, templated prose): no API keys, no network, no model calls — the
``--offline`` flag is accepted for explicitness and is always satisfied.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

CODE_DIR = Path(__file__).resolve().parent
REPO_ROOT = CODE_DIR.parent
if str(CODE_DIR) not in sys.path:
    sys.path.insert(0, str(CODE_DIR))

from src.assembler import run_deterministic_case, write_output_csv  # noqa: E402
from src.ingest import load_dataset  # noqa: E402
from src.validator import ValidationError, validate_csv_file  # noqa: E402


def generate(
    *,
    requests: str = "scored",
    dataset_dir: Path | None = None,
    out_path: Path | None = None,
    trace_dir: Path | None = None,
    validate: bool = True,
) -> dict:
    """Run the deterministic agent end-to-end and return a run summary."""
    idx = load_dataset(dataset_dir)
    chosen = idx.scored_requests if requests == "scored" else idx.sample_requests
    if out_path is None:
        out_path = REPO_ROOT / "output.csv" if requests == "scored" else CODE_DIR / "sample_candidate.csv"
    if trace_dir is None:
        trace_dir = CODE_DIR / ("traces" if requests == "scored" else "traces_samples")

    rows = [run_deterministic_case(req, idx, trace_dir=trace_dir) for req in chosen]
    write_output_csv(rows, out_path)

    digest = hashlib.sha256(out_path.read_bytes()).hexdigest()
    cache_dir = CODE_DIR / "cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    manifest = {
        "mode": "offline-deterministic",
        "llm_calls": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "estimated_cost_usd": 0,
        "cases": len(rows),
        "requests_source": "marketing_requests.csv" if requests == "scored" else "sample_marketing_requests.csv",
        "output_sha256": digest,
        "note": "No LLM is called by this agent; cache replay is identity — reruns are byte-identical.",
    }
    (cache_dir / "manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )

    if validate:
        validate_csv_file(out_path, idx, expected_requests=chosen)

    return {
        "cases": len(rows),
        "out_path": str(out_path),
        "trace_dir": str(trace_dir),
        "sha256": digest,
        "validated": validate,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--requests", choices=("scored", "samples"), default="scored")
    parser.add_argument("--dataset-dir", type=Path, default=None)
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--trace-dir", type=Path, default=None)
    parser.add_argument("--no-validate", action="store_true", help="Skip the fail-loud C10 validation pass")
    parser.add_argument("--offline", action="store_true", help="Accepted for explicitness; the agent never calls a network/API")
    args = parser.parse_args(argv)

    try:
        summary = generate(
            requests=args.requests,
            dataset_dir=args.dataset_dir,
            out_path=args.out,
            trace_dir=args.trace_dir,
            validate=not args.no_validate,
        )
    except ValidationError as exc:
        print(f"VALIDATION FAILED: {exc}", file=sys.stderr)
        return 1

    print(
        f"Wrote {summary['cases']} rows to {summary['out_path']} "
        f"(traces: {summary['trace_dir']}, sha256: {summary['sha256'][:16]}..., "
        f"validated: {summary['validated']}, llm_calls: 0)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
