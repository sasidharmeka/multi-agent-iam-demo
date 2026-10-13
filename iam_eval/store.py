"""Durable run/case documents with a transactional per-run execution lease."""

from __future__ import annotations

import copy
from datetime import UTC, datetime, timedelta
from threading import RLock


class RunStore:
    def __init__(self, project: str = "", persistent: bool = True):
        self.lock = RLock()
        self.memory = {}
        self.db = None
        if persistent:
            from google.cloud import firestore

            self.db = firestore.Client(project=project)

    def _ref(self, run_id):
        return self.db.collection("iam_evaluation_runs").document(run_id)

    def create(self, run):
        if self.db:
            self._ref(run["id"]).create(run)
        else:
            self.memory[run["id"]] = {"run": copy.deepcopy(run), "results": {}}

    def get(self, run_id):
        if self.db:
            run = self._ref(run_id).get().to_dict()
            if run is None:
                raise KeyError(run_id)
            return run
        if run_id not in self.memory:
            raise KeyError(run_id)
        return copy.deepcopy(self.memory[run_id]["run"])

    def list(self):
        if self.db:
            from google.cloud.firestore_v1 import Query

            return [
                s.to_dict()
                for s in self.db.collection("iam_evaluation_runs")
                .order_by("created_at", direction=Query.DESCENDING)
                .limit(50)
                .stream()
            ]
        return sorted(
            [copy.deepcopy(x["run"]) for x in self.memory.values()],
            key=lambda x: x["created_at"],
            reverse=True,
        )[:50]

    def results(self, run_id):
        self.get(run_id)
        if self.db:
            return [x.to_dict() for x in self._ref(run_id).collection("cases").stream()]
        return list(copy.deepcopy(self.memory[run_id]["results"]).values())

    def _claim(self, run):
        if run["status"] == "running":
            # A crashed worker must not cause an automatic repeated live query.
            if run["lease_until"] > datetime.now(UTC).isoformat():
                raise RuntimeError("An evaluation case is already running")
            raise RuntimeError("Worker interrupted; start a new run to avoid duplicate execution")
        if run["next_index"] >= len(run["case_ids"]):
            return None
        run["status"] = "running"
        run["lease_until"] = (datetime.now(UTC) + timedelta(minutes=10)).isoformat()
        return run

    def claim(self, run_id):
        if self.db:
            from google.cloud import firestore

            @firestore.transactional
            def claim_transaction(transaction):
                ref = self._ref(run_id)
                run = ref.get(transaction=transaction).to_dict()
                if run is None:
                    raise KeyError(run_id)
                claimed = self._claim(run)
                if claimed:
                    transaction.set(ref, claimed)
                return claimed

            return claim_transaction(self.db.transaction())
        with self.lock:
            run = self.get(run_id)
            claimed = self._claim(run)
            if claimed:
                self.memory[run_id]["run"] = copy.deepcopy(claimed)
            return claimed

    def finish(self, run, result):
        run["next_index"] += 1
        run["status"] = "completed" if run["next_index"] == len(run["case_ids"]) else "pending"
        if self.db:
            batch = self.db.batch()
            batch.set(self._ref(run["id"]).collection("cases").document(result["case_id"]), result)
            batch.set(self._ref(run["id"]), run)
            batch.commit()
        else:
            with self.lock:
                self.memory[run["id"]]["results"][result["case_id"]] = copy.deepcopy(result)
                self.memory[run["id"]]["run"] = copy.deepcopy(run)

    def review(self, run_id, case_id, review):
        if self.db:
            ref = self._ref(run_id).collection("cases").document(case_id)
            if not ref.get().exists:
                raise KeyError(case_id)
            ref.update({"review": review})
        else:
            with self.lock:
                self.memory[run_id]["results"][case_id]["review"] = review
