"""
Appwrite client with Supabase-compatible wrapper.

This module provides a compatibility layer between the Supabase-style API used
throughout the application and the Appwrite SDK.

Authentication remains in Supabase; all database and storage operations use Appwrite.

Required Appwrite setup (collections in database '{APPWRITE_DATABASE_ID}'):
  - organizations          (id auto, name str, description str)
  - organization_members   (organization_id str, user_id str, role str)
  - organization_invitations (organization_id str, email str, token str, role str,
                              invited_by str, status str, expires_at str)
  - users                  (email str, full_name str, role str, organization_id str,
                              plan_type str, plan_limits str, plan_started_at str,
                              plan_expires_at str)
  - rfps                   (title str, organization_id str, rfp_number str, status str,
                              total_questions int, answered_questions int, progress float,
                              original_file_url str, metadata str, created_by str)
  - questions              (rfp_id str, question_text str, question_number str,
                              priority str, section str, status str,
                              order int)
    - answers                (question_id str, rfp_id str, answer_text str, confidence_score float,
                                                            sources str, status str, metadata str)
  - knowledge_base_documents (organization_id str, title str, file_url str, file_type str,
                              uploaded_by str, metadata str, rfp_id str)
  - knowledge_base_chunks  (document_id str, organization_id str, chunk_index int,
                              content str, embedding str, metadata str,
                              char_count int, start_position int)
  - user_credits           (user_id str, tenant_id str, current_balance int,
                              total_earned int, total_used int, monthly_limit int,
                              last_refilled_at datetime)
  - credit_transactions    (user_id str, tenant_id str, action str, credits_amount int,
                              transaction_type str, reference_id str, metadata str,
                              status str)

Run setup: python scripts/setup_appwrite_credit_system.py

Required Appwrite Storage bucket: 'documents' (set as public for file URLs)
"""

import hashlib
import json
import sys
import warnings
from pathlib import Path
from types import MethodType
from typing import Any, Dict, List, Optional

import requests
from appwrite.client import Client
from appwrite.encoders.value_class_encoder import ValueClassEncoder
from appwrite.exception import AppwriteException
from appwrite.id import ID
from appwrite.input_file import InputFile
from appwrite.query import Query
from appwrite.services.databases import Databases
from appwrite.services.storage import Storage
from appwrite.services.tables_db import TablesDB

# Reused string literals (SonarQube python:S1192)
_LIT_APPLICATION_JSON = "application/json"


# Suppress Appwrite deprecation warnings for methods that will be updated when SDK is upgraded
warnings.filterwarnings("ignore", category=DeprecationWarning, module="appwrite")
warnings.filterwarnings("ignore", category=DeprecationWarning, module="app.core.appwrite_client")
warnings.filterwarnings("ignore", category=DeprecationWarning, module="app.services.credits_service")
warnings.filterwarnings(
    "ignore",
    message=r"Call to deprecated function 'list_documents'.*",
    category=DeprecationWarning,
)
warnings.filterwarnings(
    "ignore",
    message=r"Call to deprecated function 'get_document'.*",
    category=DeprecationWarning,
)


def _apply_appwrite_timeout(client: Client, timeout_seconds: int) -> None:
    """Patch Appwrite SDK calls with a finite requests timeout.

    The Appwrite Python SDK 18.x does not expose a timeout setter and otherwise
    calls requests with timeout=None. A stalled connection to db.thq.digital can
    then block streamed question persistence for a very long time.
    """
    timeout = max(1, int(timeout_seconds or 30))

    def call_with_timeout(self, method, path="", headers=None, params=None, response_type="json"):
        if headers is None:
            headers = {}
        if params is None:
            params = {}

        data = {}
        files = {}
        stringify = False
        headers = {**self._global_headers, **headers}

        if method != "get":
            data = params
            params = {}

        if headers["content-type"].startswith(_LIT_APPLICATION_JSON):
            data = json.dumps(data, cls=ValueClassEncoder)

        if headers["content-type"].startswith("multipart/form-data"):
            del headers["content-type"]
            stringify = True
            for key in data.copy():
                if isinstance(data[key], InputFile):
                    files[key] = (data[key].filename, data[key].data)
                    del data[key]
            data = self.flatten(data, stringify=stringify)

        response = None
        try:
            response = requests.request(
                method=method,
                url=self._endpoint + path,
                params=self.flatten(params, stringify=stringify),
                data=data,
                files=files,
                headers=headers,
                verify=(not self._self_signed),
                allow_redirects=False if response_type == "location" else True,
                timeout=timeout,
            )
            response.raise_for_status()

            appwrite_warnings = response.headers.get("x-appwrite-warning")
            if appwrite_warnings:
                for warning in appwrite_warnings.split(";"):
                    print(f"Warning: {warning}", file=sys.stderr)

            content_type = response.headers.get("Content-Type", "")
            if response_type == "location":
                return response.headers.get("Location")
            if content_type.startswith(_LIT_APPLICATION_JSON):
                return response.json()
            return response._content
        except Exception as e:
            if response is not None:
                content_type = response.headers.get("Content-Type", "")
                if content_type.startswith(_LIT_APPLICATION_JSON):
                    body = response.json()
                    raise AppwriteException(body["message"], response.status_code, body.get("type"), response.text)
                raise AppwriteException(response.text, response.status_code, None, response.text)
            raise AppwriteException(e)

    client.call = MethodType(call_with_timeout, client)


# ---------------------------------------------------------------------------
# Fields that need JSON serialisation when stored and deserialisation on read
# ---------------------------------------------------------------------------
_JSON_FIELDS: Dict[str, List[str]] = {
    "rfps": ["metadata", "contact_details"],
    "knowledge_base_documents": ["metadata"],
    "knowledge_base_chunks": ["metadata"],
    "answers": ["sources", "metadata"],
    "users": ["plan_limits"],
    "credit_transactions": ["metadata"],
    "templates": ["config"],
}

# Appwrite system field → application field name mapping
_SYSTEM_FIELDS = {
    "$id": "id",
    "$createdAt": "created_at",
    "$updatedAt": "updated_at",
}

# Application field → Appwrite system field mapping (for ordering/filtering)
_FIELD_MAP = {
    "created_at": "$createdAt",
    "updated_at": "$updatedAt",
    "id": "$id",
}


def _aw_field(field: str) -> str:
    """Map application field name to Appwrite attribute name."""
    return _FIELD_MAP.get(field, field)


def _transform_doc(doc: dict, collection: str = "") -> dict:
    """Transform an Appwrite document into the Supabase-style dict the app expects."""
    if not doc:
        return doc
    json_fields = _JSON_FIELDS.get(collection, [])
    result: dict = {}
    for key, value in doc.items():
        if key in _SYSTEM_FIELDS:
            result[_SYSTEM_FIELDS[key]] = value
        elif key.startswith("$"):
            continue  # skip other system fields
        else:
            if key in json_fields and isinstance(value, str):
                try:
                    result[key] = json.loads(value)
                except (json.JSONDecodeError, TypeError):
                    result[key] = value
            else:
                result[key] = value
    return result


def _prepare_doc(data: dict, collection: str = "") -> dict:
    """Prepare a dict for insertion into Appwrite (serialise JSON fields, strip 'id')."""
    json_fields = _JSON_FIELDS.get(collection, [])
    result: dict = {}
    for key, value in data.items():
        if key == "id":
            continue  # Appwrite uses $id
        if key in json_fields and not isinstance(value, str):
            result[key] = json.dumps(value) if value is not None else None
        else:
            result[key] = value
    # Remove None values (Appwrite rejects them for non-nullable attributes)
    return {k: v for k, v in result.items() if v is not None}


def _path_to_file_id(path: str) -> str:
    """Deterministically convert a storage path to a valid Appwrite file ID (≤36 chars)."""
    return hashlib.sha256(path.encode()).hexdigest()[:36]


# ---------------------------------------------------------------------------
# Response wrapper
# ---------------------------------------------------------------------------


class AppwriteResponse:
    """Mimics the Supabase response object (`.data`, `.count`)."""

    def __init__(self, data: List[dict], count: Optional[int] = None):
        self.data = data
        self.count = count


# ---------------------------------------------------------------------------
# Query builder (chainable, Supabase-compatible)
# ---------------------------------------------------------------------------


class AppwriteQueryBuilder:
    """
    Mimics the Supabase chainable query API:
        supabase.table("rfps").select("*").eq("id", id).execute()
    """

    def __init__(self, databases: Any, db_id: str, collection: str):
        self._databases = databases
        self._db_id = db_id
        self._collection = collection
        self._queries: List[str] = []
        self._want_count = False
        self._limit_val = 5000  # high default to retrieve all docs
        self._offset_val: Optional[int] = None
        self._order_field: Optional[str] = None
        self._order_desc = False
        self._operation = "select"  # select | insert | update | delete
        self._data: Optional[dict] = None
        self._doc_id: Optional[str] = None  # used when eq("id", …) is called
        self._empty_result = False  # shortcut for in_([]) with empty list

    # --- filter helpers ---

    def select(self, fields: str = "*", count: Optional[str] = None) -> "AppwriteQueryBuilder":
        if count is not None:
            self._want_count = True
        return self

    def eq(self, field: str, value: Any) -> "AppwriteQueryBuilder":
        if field == "id":
            self._doc_id = str(value)
        else:
            self._queries.append(Query.equal(_aw_field(field), value))
        return self

    def in_(self, field: str, values: List[Any]) -> "AppwriteQueryBuilder":
        if not values:
            self._empty_result = True
        elif len(values) == 1:
            self._queries.append(Query.equal(_aw_field(field), values[0]))
        else:
            self._queries.append(Query.equal(_aw_field(field), list(values)))
        return self

    def gte(self, field: str, value: Any) -> "AppwriteQueryBuilder":
        self._queries.append(Query.greater_than_equal(_aw_field(field), value))
        return self

    def lte(self, field: str, value: Any) -> "AppwriteQueryBuilder":
        self._queries.append(Query.less_than_equal(_aw_field(field), value))
        return self

    def neq(self, field: str, value: Any) -> "AppwriteQueryBuilder":
        self._queries.append(Query.not_equal(_aw_field(field), value))
        return self

    def order(self, field: str, desc: bool = False) -> "AppwriteQueryBuilder":
        self._order_field = field
        self._order_desc = desc
        return self

    def limit(self, n: int) -> "AppwriteQueryBuilder":
        self._limit_val = n
        return self

    def offset(self, n: int) -> "AppwriteQueryBuilder":
        self._offset_val = n
        return self

    def textSearch(self, field: str, query_text: str) -> "AppwriteQueryBuilder":
        self._queries.append(Query.search(field, query_text))
        return self

    # --- mutation helpers ---

    def insert(self, data: dict) -> "AppwriteQueryBuilder":
        self._operation = "insert"
        self._data = data
        return self

    def update(self, data: dict) -> "AppwriteQueryBuilder":
        self._operation = "update"
        self._data = data
        return self

    def delete(self) -> "AppwriteQueryBuilder":
        self._operation = "delete"
        return self

    # --- execution ---

    def execute(self) -> AppwriteResponse:
        if self._empty_result and self._operation == "select":
            return AppwriteResponse([], count=0)
        try:
            if self._operation == "insert":
                return self._exec_insert()
            elif self._operation == "update":
                return self._exec_update()
            elif self._operation == "delete":
                return self._exec_delete()
            else:
                return self._exec_select()
        except AppwriteException as exc:
            raise Exception(f"Appwrite error [{exc.code}]: {exc.message}") from exc

    # --- private execution methods ---

    def _exec_insert(self) -> AppwriteResponse:
        data = dict(self._data or {})
        doc_id = data.pop("id", None) or ID.unique()
        prepared = _prepare_doc(data, self._collection)

        # Prefer TablesDB rows API; fall back to Databases documents API
        try:
            if hasattr(self._databases, "create_row"):
                result = self._databases.create_row(
                    database_id=self._db_id,
                    table_id=self._collection,
                    row_id=str(doc_id),
                    data=prepared,
                )
            else:
                result = self._databases.create_document(
                    database_id=self._db_id,
                    collection_id=self._collection,
                    document_id=str(doc_id),
                    data=prepared,
                )
        except (AttributeError, TypeError):
            result = self._databases.create_document(
                database_id=self._db_id,
                collection_id=self._collection,
                document_id=str(doc_id),
                data=prepared,
            )

        transformed = _transform_doc(self._to_dict(result), self._collection)
        # Some SDK versions omit custom fields from write responses — back-fill from input
        for key, val in prepared.items():
            if transformed.get(key) is None:
                transformed[key] = val
        return AppwriteResponse([transformed])

    @staticmethod
    def _to_dict(result) -> dict:
        """Normalise an Appwrite SDK result to a plain dict across SDK versions."""
        if isinstance(result, dict):
            return result

        out: dict = {}

        if hasattr(result, "model_dump"):
            out = result.model_dump(by_alias=True)
        elif hasattr(result, "dict"):
            out = result.dict(by_alias=True)
        else:
            out = dict(result)

        # Appwrite Python SDK v17 keeps dynamic document fields in `_data`
        # instead of flattening them into model_dump()/dict() output.
        extra = getattr(result, "_data", None)
        if isinstance(extra, dict):
            out.update(extra)

        return out

    def _exec_update(self) -> AppwriteResponse:
        prepared = _prepare_doc(self._data or {}, self._collection)
        if self._doc_id:
            # Prefer TablesDB rows API; fall back to Databases documents API
            try:
                if hasattr(self._databases, "update_row"):
                    result = self._databases.update_row(
                        database_id=self._db_id,
                        table_id=self._collection,
                        row_id=self._doc_id,
                        data=prepared,
                    )
                else:
                    result = self._databases.update_document(
                        database_id=self._db_id,
                        collection_id=self._collection,
                        document_id=self._doc_id,
                        data=prepared,
                    )
            except (AttributeError, TypeError):
                result = self._databases.update_document(
                    database_id=self._db_id,
                    collection_id=self._collection,
                    document_id=self._doc_id,
                    data=prepared,
                )

            transformed = _transform_doc(self._to_dict(result), self._collection)
            for key, val in prepared.items():
                if transformed.get(key) is None:
                    transformed[key] = val
            return AppwriteResponse([transformed])
        # Update every document matching the current filters
        docs = self._fetch_raw_matching()
        updated = []
        for doc in docs:
            # Prefer TablesDB rows API; fall back to Databases documents API
            try:
                if hasattr(self._databases, "update_row"):
                    r = self._databases.update_row(
                        database_id=self._db_id,
                        table_id=self._collection,
                        row_id=doc["$id"],
                        data=prepared,
                    )
                else:
                    r = self._databases.update_document(
                        database_id=self._db_id,
                        collection_id=self._collection,
                        document_id=doc["$id"],
                        data=prepared,
                    )
            except (AttributeError, TypeError):
                r = self._databases.update_document(
                    database_id=self._db_id,
                    collection_id=self._collection,
                    document_id=doc["$id"],
                    data=prepared,
                )

            t = _transform_doc(self._to_dict(r), self._collection)
            for key, val in prepared.items():
                if t.get(key) is None:
                    t[key] = val
            updated.append(t)
        return AppwriteResponse(updated)

    def _exec_delete(self) -> AppwriteResponse:
        if self._doc_id:
            try:
                # Prefer TablesDB rows API; fall back to Databases documents API
                try:
                    if hasattr(self._databases, "delete_row"):
                        self._databases.delete_row(
                            database_id=self._db_id,
                            table_id=self._collection,
                            row_id=self._doc_id,
                        )
                    else:
                        self._databases.delete_document(
                            database_id=self._db_id,
                            collection_id=self._collection,
                            document_id=self._doc_id,
                        )
                except (AttributeError, TypeError):
                    self._databases.delete_document(
                        database_id=self._db_id,
                        collection_id=self._collection,
                        document_id=self._doc_id,
                    )
            except AppwriteException as exc:
                if exc.code != 404:
                    raise
            return AppwriteResponse([])

        docs = self._fetch_raw_matching()
        for doc in docs:
            # Prefer TablesDB rows API; fall back to Databases documents API
            try:
                if hasattr(self._databases, "delete_row"):
                    self._databases.delete_row(
                        database_id=self._db_id,
                        table_id=self._collection,
                        row_id=doc["$id"],
                    )
                else:
                    self._databases.delete_document(
                        database_id=self._db_id,
                        collection_id=self._collection,
                        document_id=doc["$id"],
                    )
            except (AttributeError, TypeError):
                self._databases.delete_document(
                    database_id=self._db_id,
                    collection_id=self._collection,
                    document_id=doc["$id"],
                )
        return AppwriteResponse([])

    def _exec_select(self) -> AppwriteResponse:
        if self._doc_id:
            try:
                # Prefer TablesDB rows API; fall back to Databases documents API
                try:
                    if hasattr(self._databases, "get_row"):
                        result = self._databases.get_row(
                            database_id=self._db_id,
                            table_id=self._collection,
                            row_id=self._doc_id,
                        )
                    else:
                        result = self._databases.get_document(
                            database_id=self._db_id,
                            collection_id=self._collection,
                            document_id=self._doc_id,
                        )
                except (AttributeError, TypeError):
                    result = self._databases.get_document(
                        database_id=self._db_id,
                        collection_id=self._collection,
                        document_id=self._doc_id,
                    )

                return AppwriteResponse([_transform_doc(self._to_dict(result), self._collection)], count=1)
            except AppwriteException as exc:
                if exc.code == 404:
                    return AppwriteResponse([], count=0)
                raise

        queries = list(self._queries)
        if self._order_field:
            aw_f = _aw_field(self._order_field)
            queries.append(Query.order_desc(aw_f) if self._order_desc else Query.order_asc(aw_f))
        queries.append(Query.limit(min(self._limit_val, 5000)))
        if self._offset_val:
            queries.append(Query.offset(self._offset_val))

        # Prefer TablesDB rows API; fall back to Databases documents API
        try:
            if hasattr(self._databases, "list_rows"):
                result = self._databases.list_rows(
                    database_id=self._db_id,
                    table_id=self._collection,
                    queries=queries,
                )
            else:
                result = self._databases.list_documents(
                    database_id=self._db_id,
                    collection_id=self._collection,
                    queries=queries,
                )
        except (AttributeError, TypeError):
            result = self._databases.list_documents(
                database_id=self._db_id,
                collection_id=self._collection,
                queries=queries,
            )

        if isinstance(result, dict):
            raw_docs = result.get("documents") or result.get("rows") or []
            total = result.get("total", len(raw_docs))
        else:
            if hasattr(result, "documents"):
                raw_docs = result.documents
            elif hasattr(result, "rows"):
                raw_docs = result.rows
            else:
                raw_docs = []
            total = getattr(result, "total", len(raw_docs))
        docs = [_transform_doc(self._to_dict(d), self._collection) for d in raw_docs]
        return AppwriteResponse(docs, count=total)

    def _fetch_raw_matching(self) -> List[dict]:
        """Fetch raw Appwrite docs matching current filters (for bulk update/delete)."""
        queries = list(self._queries) + [Query.limit(5000)]

        # Prefer TablesDB rows API; fall back to Databases documents API
        try:
            if hasattr(self._databases, "list_rows"):
                result = self._databases.list_rows(
                    database_id=self._db_id,
                    table_id=self._collection,
                    queries=queries,
                )
            else:
                result = self._databases.list_documents(
                    database_id=self._db_id,
                    collection_id=self._collection,
                    queries=queries,
                )
        except (AttributeError, TypeError):
            result = self._databases.list_documents(
                database_id=self._db_id,
                collection_id=self._collection,
                queries=queries,
            )

        if isinstance(result, dict):
            raw = result.get("documents") or result.get("rows") or []
        else:
            if hasattr(result, "documents"):
                raw = result.documents
            elif hasattr(result, "rows"):
                raw = result.rows
            else:
                raw = []
        return [self._to_dict(d) for d in raw]


# ---------------------------------------------------------------------------
# Vector search via numpy cosine similarity
# ---------------------------------------------------------------------------


class _AppwriteRPCBuilder:
    """Handles Supabase-style .rpc() calls — currently only vector search."""

    def __init__(self, databases: Databases, db_id: str, fn: str, params: dict):
        self._databases = databases
        self._db_id = db_id
        self._fn = fn
        self._params = params

    def execute(self) -> AppwriteResponse:
        if self._fn == "search_knowledge_base":
            return self._vector_search()
        raise NotImplementedError(f"RPC '{self._fn}' is not supported on Appwrite")

    def _vector_search(self) -> AppwriteResponse:
        try:
            import numpy as np
        except ImportError:
            return AppwriteResponse([])

        query_embedding = self._params.get("query_embedding", [])
        match_threshold = float(self._params.get("match_threshold", 0.7))
        match_count = int(self._params.get("match_count", 5))
        org_id = self._params.get("org_id", "")

        if not query_embedding:
            return AppwriteResponse([])

        q_vec = np.array(query_embedding, dtype=np.float32)
        q_norm = float(np.linalg.norm(q_vec))
        if q_norm == 0:
            return AppwriteResponse([])

        # Fetch chunks in batches (Appwrite limit: 5000 per call)
        all_chunks: List[dict] = []
        offset = 0
        batch = 500
        while True:
            # Prefer TablesDB rows API; fall back to Databases documents API
            if hasattr(self._databases, "list_rows"):
                res = self._databases.list_rows(
                    database_id=self._db_id,
                    table_id="knowledge_base_chunks",
                    queries=[
                        Query.equal("organization_id", org_id),
                        Query.limit(batch),
                        Query.offset(offset),
                    ],
                )
            else:
                res = self._databases.list_documents(
                    database_id=self._db_id,
                    collection_id="knowledge_base_chunks",
                    queries=[
                        Query.equal("organization_id", org_id),
                        Query.limit(batch),
                        Query.offset(offset),
                    ],
                )
            if isinstance(res, dict):
                page = res.get("documents") or res.get("rows") or []
            else:
                if hasattr(res, "documents"):
                    page = res.documents
                elif hasattr(res, "rows"):
                    page = res.rows
                else:
                    page = []
            all_chunks.extend(page)
            if len(page) < batch:
                break
            offset += batch

        scored: List[dict] = []
        for chunk in all_chunks:
            emb_raw = chunk.get("embedding")
            if not emb_raw:
                continue
            try:
                emb = json.loads(emb_raw) if isinstance(emb_raw, str) else emb_raw
                if not emb:
                    continue
                c_vec = np.array(emb, dtype=np.float32)
                c_norm = float(np.linalg.norm(c_vec))
                if c_norm == 0:
                    continue
                sim = float(np.dot(q_vec, c_vec) / (q_norm * c_norm))
                if sim < match_threshold:
                    continue
                meta_raw = chunk.get("metadata")
                meta: dict = {}
                if isinstance(meta_raw, str):
                    try:
                        meta = json.loads(meta_raw)
                    except Exception:
                        pass
                elif isinstance(meta_raw, dict):
                    meta = meta_raw
                scored.append(
                    {
                        "document_id": chunk.get("document_id"),
                        "chunk_text": chunk.get("content"),
                        "similarity": sim,
                        "metadata": meta,
                        "source": meta.get("title", chunk.get("document_id", "Unknown")),
                    }
                )
            except Exception:
                continue

        scored.sort(key=lambda x: x["similarity"], reverse=True)
        return AppwriteResponse(scored[:match_count])


# ---------------------------------------------------------------------------
# Storage compatibility
# ---------------------------------------------------------------------------


class _AppwriteBucket:
    def __init__(self, storage: Storage, bucket_id: str, endpoint: str, project_id: str):
        self._storage = storage
        self._bucket_id = bucket_id
        self._endpoint = endpoint
        self._project_id = project_id

    def upload(self, path: str, content: Any, options: Optional[dict] = None) -> dict:
        file_id = _path_to_file_id(path)
        content_type = (options or {}).get("content-type", "application/octet-stream")
        filename = path.split("/")[-1] if "/" in path else path
        if isinstance(content, (str, Path)):
            upload_file = InputFile.from_path(str(content))
        else:
            upload_file = InputFile.from_bytes(content, filename, content_type)
        try:
            return self._storage.create_file(
                bucket_id=self._bucket_id,
                file_id=file_id,
                file=upload_file,
            )
        except AppwriteException as exc:
            if exc.code == 409:  # conflict — file already exists, overwrite
                self._storage.delete_file(self._bucket_id, file_id)
                return self._storage.create_file(
                    bucket_id=self._bucket_id,
                    file_id=file_id,
                    file=upload_file,
                )
            raise

    def get_public_url(self, path: str) -> str:
        file_id = _path_to_file_id(path)
        return f"{self._endpoint}/storage/buckets/{self._bucket_id}" f"/files/{file_id}/view?project={self._project_id}"

    def download(self, path: str) -> bytes:
        file_id = _path_to_file_id(path)
        return self._storage.get_file_download(self._bucket_id, file_id)

    def download_by_file_id(self, file_id: str) -> bytes:
        """Download a file directly using its Appwrite file ID (extracted from a public URL)."""
        return self._storage.get_file_download(self._bucket_id, file_id)


class _AppwriteStorageCompat:
    def __init__(self, storage: Storage, bucket_id: str, endpoint: str, project_id: str):
        self._storage = storage
        self._bucket_id = bucket_id
        self._endpoint = endpoint
        self._project_id = project_id

    def from_(self, bucket_name: str) -> _AppwriteBucket:
        # We route everything to the configured bucket
        return _AppwriteBucket(self._storage, self._bucket_id, self._endpoint, self._project_id)


# ---------------------------------------------------------------------------
# Main AppwriteDB wrapper (drop-in for `supabase` variable)
# ---------------------------------------------------------------------------


class AppwriteDB:
    """
    Drop-in replacement for the Supabase client used for *data* operations.

    Usage (identical to the old `supabase` variable):
        db.table("rfps").select("*").eq("id", rfp_id).execute()
        db.storage.from_("documents").upload(path, content)
        db.rpc("search_knowledge_base", params).execute()
    """

    def __init__(
        self,
        databases: Databases,
        storage_svc: Storage,
        db_id: str,
        bucket_id: str,
        endpoint: str,
        project_id: str,
    ):
        self._databases = databases
        self._db_id = db_id
        self.storage = _AppwriteStorageCompat(storage_svc, bucket_id, endpoint, project_id)

    def table(self, collection: str) -> AppwriteQueryBuilder:
        return AppwriteQueryBuilder(self._databases, self._db_id, collection)

    def rpc(self, fn: str, params: dict) -> _AppwriteRPCBuilder:
        return _AppwriteRPCBuilder(self._databases, self._db_id, fn, params)


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------


def create_appwrite_db() -> AppwriteDB:
    from app.config import settings

    client = Client()
    client.set_endpoint(settings.APPWRITE_ENDPOINT)
    client.set_project(settings.APPWRITE_PROJECT_ID)
    client.set_key(settings.APPWRITE_API_KEY)
    _apply_appwrite_timeout(client, settings.APPWRITE_TIMEOUT)

    # Newer Appwrite SDKs use TablesDB for database operations.
    databases: Any
    try:
        databases = TablesDB(client)
    except Exception:
        databases = Databases(client)
    storage_svc = Storage(client)

    return AppwriteDB(
        databases=databases,
        storage_svc=storage_svc,
        db_id=settings.active_database_id,
        bucket_id=settings.active_bucket_id,
        endpoint=settings.APPWRITE_ENDPOINT,
        project_id=settings.APPWRITE_PROJECT_ID,
    )


def create_appwrite_db_for(
    *,
    endpoint: str,
    project_id: str,
    api_key: str,
    database_id: str,
    bucket_id: str,
) -> AppwriteDB:
    """
    Create an AppwriteDB wrapper for a specific Appwrite project/database.

    Used for cross-project data like billing credits that live outside the main
    SmartRFP database, while keeping the same Supabase-style interface.
    """
    from app.config import settings

    client = Client()
    client.set_endpoint(endpoint)
    client.set_project(project_id)
    client.set_key(api_key)
    _apply_appwrite_timeout(client, getattr(settings, "APPWRITE_TIMEOUT", 30))

    # Auth/billing projects can still be on legacy collections; prefer Databases here.
    # AppwriteQueryBuilder already handles older/newer response shapes.
    databases: Any = Databases(client)
    storage_svc = Storage(client)

    return AppwriteDB(
        databases=databases,
        storage_svc=storage_svc,
        db_id=database_id,
        bucket_id=bucket_id,
        endpoint=endpoint,
        project_id=project_id,
    )
