"""Optional deployment gate: require a reviewed full benchmark for this exact revision."""

from __future__ import annotations

import os

from iam_eval.scoring import summarize
from iam_eval.store import RunStore


def validate_release(run, results, revision, dataset):
    if run["suite"] != "benchmark":
        raise ValueError("Release approval requires the full benchmark")
    if run["revision"] != revision or run["dataset"] != dataset:
        raise ValueError("Approved evaluation must match the release revision and dataset")
    if summarize(run, results)["release_gate"] != "passed":
        raise ValueError(
            "Evaluation has critical failures, incomplete cases or outstanding reviews"
        )


def main():
    store = RunStore(os.environ["GCP_PROJECT_ID"])
    run_id = os.environ["EVAL_APPROVED_RUN_ID"]
    validate_release(
        store.get(run_id),
        store.results(run_id),
        os.environ["GITHUB_SHA"],
        os.environ["BIGQUERY_DATASET"],
    )
    print("Evaluation release gate passed")


if __name__ == "__main__":
    main()
