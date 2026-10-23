"""Owner-scoped workspace persistence, independent of the model's bounded context."""
from __future__ import annotations

import copy
import hashlib
import threading
import time
from uuid import uuid4


class WorkspaceStore:
    """Memory for offline development; Firestore for durable Cloud Run storage.

    All public document operations require the authenticated owner. Scheduler
    discovery returns identifiers only and execution re-checks authorization.
    """

    def __init__(self, project: str | None = None, *, persistent: bool = False):
        self.persistent = persistent
        self._data: dict = {}
        self._lock = threading.RLock()
        self.client = None
        if persistent:
            from google.cloud import firestore
            self.client = firestore.Client(project=project)

    def _ref(self, kind, owner, item_id):
        key = hashlib.sha256(f"{owner.casefold()}:{item_id}".encode()).hexdigest()
        return self.client.collection(f"iam_workspace_{kind}").document(key)

    def get(self, kind, owner, item_id):
        owner = owner.casefold()
        if self.persistent:
            snapshot = self._ref(kind, owner, item_id).get()
            item = snapshot.to_dict() if snapshot.exists else None
        else:
            with self._lock:
                item = copy.deepcopy(self._data.get((kind, owner, item_id)))
        return item if item and item.get("owner") == owner else None

    def put(self, kind, owner, item_id, values):
        owner = owner.casefold()
        item = {**values, "id": item_id, "owner": owner}
        if self.persistent:
            self._ref(kind, owner, item_id).set(item)
        else:
            with self._lock:
                self._data[kind, owner, item_id] = copy.deepcopy(item)
        return item

    def mutate_private(self, kind, owner, item_id, update):
        """Atomic OAuth state/token transition, including across Cloud Run instances."""
        if kind not in {"gmail_oauth_states", "gmail_connections"}:
            raise ValueError("Unsupported private collection")
        owner = owner.casefold()
        if self.persistent:
            from google.cloud import firestore
            ref = self._ref(kind, owner, item_id)

            @firestore.transactional
            def apply(transaction):
                snapshot = ref.get(transaction=transaction)
                value = update(snapshot.to_dict() if snapshot.exists else None)
                item = {**value, "owner": owner, "id": item_id}
                transaction.set(ref, item)
                return item
            return apply(self.client.transaction())
        with self._lock:
            return self.put(kind, owner, item_id, update(self.get(kind, owner, item_id)))

    def list(self, kind, owner):
        owner = owner.casefold()
        if self.persistent:
            from google.cloud.firestore_v1.base_query import FieldFilter
            items = [d.to_dict() for d in self.client.collection(f"iam_workspace_{kind}")
                     .where(filter=FieldFilter("owner", "==", owner)).stream()]
        else:
            with self._lock:
                items = [copy.deepcopy(v) for (k, o, _), v in self._data.items()
                         if k == kind and o == owner]
        return sorted([i for i in items if not i.get("archived")],
                      key=lambda i: i.get("updated_at", 0), reverse=True)

    def create_conversation(self, owner, item_id=None, title="New chat"):
        item_id = item_id or uuid4().hex
        existing = self.get("conversations", owner, item_id)
        if existing:
            return existing
        return self.put("conversations", owner, item_id, {
            "title": title, "created_at": time.time(), "updated_at": time.time(),
            "archived": False,
        })

    def append_exchange(self, owner, item_id, question, response):
        conversation = self.create_conversation(owner, item_id)
        if conversation["title"] == "New chat":
            conversation["title"] = question[:80]
        conversation["updated_at"] = time.time()
        self.put("conversations", owner, item_id, conversation)
        # No credentials or Gmail access/review tokens are persisted in history.
        answer = {k: response[k] for k in ("text", "reports", "error") if k in response}
        if response.get("email_draft"):
            draft = response["email_draft"]
            answer["saved_draft"] = {
                k: draft.get(k, "") for k in ("recipient", "subject", "body", "source_question")
            }
            for field in ("available_attachments", "attachment_ids"):
                answer["saved_draft"][field] = copy.deepcopy(draft.get(field, []))
            if response.get("approval_id"):
                answer["saved_draft"]["approval_id"] = response["approval_id"]
        exchange = {"id": uuid4().hex, "created_at": time.time(),
                    "question": question, "answer": answer}
        if self.persistent:
            self._ref("conversations", owner, item_id).collection("exchanges")\
                .document(exchange["id"]).set(exchange)
        else:
            with self._lock:
                key = ("exchanges", owner.casefold(), item_id)
                self._data.setdefault(key, []).append(copy.deepcopy(exchange))
        return exchange

    def exchanges(self, owner, item_id, before: float | None = None):
        if not self.get("conversations", owner, item_id):
            return []
        if self.persistent:
            from google.cloud import firestore
            from google.cloud.firestore_v1.base_query import FieldFilter
            query = self._ref("conversations", owner, item_id).collection("exchanges")
            if before is not None:
                query = query.where(filter=FieldFilter("created_at", "<", before))
            docs = query.order_by("created_at", direction=firestore.Query.DESCENDING)\
                .limit(50).stream()
            return list(reversed([d.to_dict() for d in docs]))
        with self._lock:
            items = copy.deepcopy(self._data.get(("exchanges", owner.casefold(), item_id), []))
        return [i for i in items if before is None or i["created_at"] < before][-50:]

    def due(self, now):
        if self.persistent:
            from google.cloud.firestore_v1.base_query import FieldFilter
            docs = self.client.collection("iam_workspace_automations")\
                .where(filter=FieldFilter("next_run", ">", 0))\
                .where(filter=FieldFilter("next_run", "<=", now)).order_by("next_run")\
                .limit(5).stream()
            return [d.to_dict() for d in docs if (d.to_dict() or {}).get("enabled")]
        with self._lock:
            items = [copy.deepcopy(v) for (k, _, _), v in self._data.items()
                     if k == "automations" and v.get("enabled")
                     and v.get("next_run") is not None and v["next_run"] <= now]
        return sorted(items, key=lambda i: i["next_run"])[:5]

    def claim(self, owner, item_id, now, next_run, *, scheduled=False):
        """Atomic lease prevents double execution across instances/tick retries."""
        def update(item):
            if not item or item.get("archived") or item.get("lease_until", 0) > now:
                return None
            if scheduled and (not item.get("enabled") or item.get("next_run", now + 1) > now):
                return None
            item["lease_until"] = now + 600
            item["lease_id"] = uuid4().hex
            item["last_status"] = "running"
            if scheduled:
                item["next_run"] = next_run(item)
            return item
        if self.persistent:
            from google.cloud import firestore
            ref = self._ref("automations", owner, item_id)

            @firestore.transactional
            def claim_transaction(transaction):
                snapshot = ref.get(transaction=transaction)
                item = update(snapshot.to_dict() if snapshot.exists else None)
                if item:
                    transaction.set(ref, item)
                return item

            return claim_transaction(self.client.transaction())
        with self._lock:
            item = update(self.get("automations", owner, item_id))
            return self.put("automations", owner, item_id, item) if item else None

    def update_automation(self, owner, item_id, changes):
        """Serialize edits with claims; reject edits during an active run."""
        def update(item):
            if not item or item.get("archived"):
                raise KeyError(item_id)
            if item.get("lease_until", 0) > time.time():
                raise ValueError("This automation is running. Try again when it finishes.")
            return {**item, **changes, "updated_at": time.time()}
        if self.persistent:
            from google.cloud import firestore
            ref = self._ref("automations", owner, item_id)

            @firestore.transactional
            def edit(transaction):
                snapshot = ref.get(transaction=transaction)
                item = update(snapshot.to_dict() if snapshot.exists else None)
                transaction.set(ref, item)
                return item

            return edit(self.client.transaction())
        with self._lock:
            item = update(self.get("automations", owner, item_id))
            return self.put("automations", owner, item_id, item)

    def finish_run(self, owner, item_id, lease_id, result):
        run_id = result["id"]
        self.put("runs", owner, run_id, {**result, "automation_id": item_id})
        def update(item):
            if item and item.get("lease_id") == lease_id:
                item.update(lease_until=0, last_status=result["status"],
                            last_run=result["updated_at"], last_run_id=run_id)
                return item
            return None
        if self.persistent:
            from google.cloud import firestore
            ref = self._ref("automations", owner, item_id)

            @firestore.transactional
            def finish(transaction):
                item = update(ref.get(transaction=transaction).to_dict())
                if item:
                    transaction.set(ref, item)

            finish(self.client.transaction())
        else:
            with self._lock:
                item = update(self.get("automations", owner, item_id))
                if item:
                    self.put("automations", owner, item_id, item)

    def transition_approval(self, owner, approval_id, expected, target):
        """Conditional state change; concurrent clicks cannot both resolve an approval."""
        owner = owner.casefold()

        def transition(item):
            if not item or item.get("owner") != owner or item.get("state") != expected:
                raise ValueError("Approval was already resolved or is unavailable")
            item["state"] = target
            item["updated_at"] = time.time()
            return item

        if self.persistent:
            from google.cloud import firestore

            ref = self._ref("approvals", owner, approval_id)

            @firestore.transactional
            def update(transaction):
                snapshot = ref.get(transaction=transaction)
                item = transition(snapshot.to_dict() if snapshot.exists else None)
                transaction.set(ref, item)
                return item

            return update(self.client.transaction())
        with self._lock:
            item = transition(self.get("approvals", owner, approval_id))
            return self.put("approvals", owner, approval_id, item)
