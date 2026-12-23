"""Permanent tests enforcing cross-account ownership isolation across all dataset routes."""

from __future__ import annotations

from pathlib import Path
import typing
from typing import Any

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from pydantic import BaseModel

import app.main as app_main
from app.auth import AuthenticatedUser, get_current_user
from app.main import app


USER_A = AuthenticatedUser(user_id="owner-user-a", email="a@example.com")
USER_B = AuthenticatedUser(user_id="attacker-user-b", email="b@example.com")

SAMPLE_CSV = (
    b"name,age,joined,score\n"
    b"Alice,30,2024-01-15,91.5\n"
    b"Bob,25,2024-02-20,88.0\n"
    b"Charlie,35,2024-03-10,95.0\n"
)

SAMPLE_STEPS = [
    {
        "action": "standardize_category",
        "params": {"column": "name", "mapping": {"Alice": "Alice"}},
        "description": "Test step",
        "severity": "medium",
    }
]


def _type_has_field(tp: Any, field_name: str, seen: set[Any] | None = None) -> bool:
    """Return True if a type annotation or nested Pydantic model exposes `field_name`."""
    if tp is None:
        return False
    if seen is None:
        seen = set()
    try:
        if tp in seen:
            return False
        seen.add(tp)
    except TypeError:
        pass

    if isinstance(tp, type) and issubclass(tp, BaseModel):
        if field_name in tp.model_fields:
            return True
        return any(_type_has_field(f.annotation, field_name, seen) for f in tp.model_fields.values())

    return any(_type_has_field(arg, field_name, seen) for arg in typing.get_args(tp))


def _is_dataset_route(route: APIRoute) -> bool:
    """Return True if an APIRoute accepts a dataset id in path, query, header, cookie, or body."""
    if route.path.startswith("/datasets/"):
        return True
    if "{dataset_id}" in route.path:
        return True

    param_fields = (
        list(route.dependant.path_params)
        + list(route.dependant.query_params)
        + list(route.dependant.header_params)
        + list(route.dependant.cookie_params)
    )
    if any(p.alias == "dataset_id" or p.name == "dataset_id" for p in param_fields):
        return True

    for body_param in route.dependant.body_params:
        ann = getattr(body_param.field_info, "annotation", None) or getattr(body_param, "type_", None)
        if _type_has_field(ann, "dataset_id"):
            return True

    return False


def _discover_dataset_routes() -> list[APIRoute]:
    return [r for r in app.routes if isinstance(r, APIRoute) and _is_dataset_route(r)]


def _direct_dependency_calls(route: APIRoute) -> list[Any]:
    return [dep.call for dep in route.dependant.dependencies if dep.call is not None]


def test_all_dataset_routes_use_shared_ownership_dependency() -> None:
    """Fail if any existing or newly added dataset route lacks the shared ownership dependency."""
    shared_dep = getattr(app_main, "require_dataset_ownership", None)
    assert shared_dep is not None and callable(shared_dep), (
        "app.main.require_dataset_ownership shared dependency is missing"
    )

    dataset_routes = _discover_dataset_routes()
    route_keys = {(method, route.path) for route in dataset_routes for method in (route.methods or set())}

    expected_routes = {
        ("GET", "/datasets/{dataset_id}/profile"),
        ("GET", "/datasets/{dataset_id}/suggestions"),
        ("GET", "/datasets/{dataset_id}/columns/{column}/date-analysis"),
        ("GET", "/datasets/{dataset_id}/validation"),
        ("GET", "/datasets/{dataset_id}/cross-column-validation"),
        ("POST", "/datasets/{dataset_id}/pipeline"),
        ("GET", "/datasets/{dataset_id}/pipeline"),
        ("POST", "/datasets/{dataset_id}/apply"),
        ("POST", "/datasets/{dataset_id}/preview"),
        ("GET", "/datasets/{dataset_id}/download-cleaned"),
        ("GET", "/datasets/{dataset_id}/chart-data"),
        ("POST", "/chat"),
    }
    assert expected_routes.issubset(route_keys), (
        f"Missing expected dataset routes: {sorted(expected_routes - route_keys)}"
    )

    missing_dep = [
        (sorted(route.methods or set()), route.path)
        for route in dataset_routes
        if shared_dep not in _direct_dependency_calls(route)
    ]
    assert not missing_dep, (
        f"Dataset routes missing shared Depends(require_dataset_ownership): {missing_dep}"
    )


def _call_route(client: TestClient, method: str, path: str, dataset_id: str, **kwargs: Any):
    formatted_path = path.format(dataset_id=dataset_id, column="joined")
    return client.request(method, formatted_path, **kwargs)


def test_cross_account_403_cold_and_warm_cache_on_all_dataset_routes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Account A loads/warms cache; Account B gets 403 on EVERY dataset route (cold and warm)."""
    monkeypatch.setenv("GEMINI_API_KEY", "")
    prev_user_override = app.dependency_overrides.get(get_current_user)
    created_storage_paths: list[str] = []

    def set_user(user: AuthenticatedUser) -> None:
        app.dependency_overrides[get_current_user] = lambda: user

    try:
        app_main.DATASETS.clear()
        client = TestClient(app)

        # 1. Account A uploads a dataset
        set_user(USER_A)
        upload_res = client.post(
            "/upload",
            files={"file": ("isolation_test.csv", SAMPLE_CSV, "text/csv")},
        )
        assert upload_res.status_code == 200, upload_res.text
        dataset_id = upload_res.json()["dataset_id"]

        from app.database import get_db
        from app.models import Dataset

        db_gen = app.dependency_overrides[get_db]()
        db = next(db_gen)
        try:
            ds_row = db.query(Dataset).filter(Dataset.id == dataset_id).first()
            if ds_row and ds_row.raw_storage_path:
                created_storage_paths.append(ds_row.raw_storage_path)
        finally:
            try:
                next(db_gen)
            except StopIteration:
                pass

        route_calls: list[tuple[str, str, dict[str, Any]]] = [
            ("GET", "/datasets/{dataset_id}/profile", {}),
            ("GET", "/datasets/{dataset_id}/suggestions", {}),
            ("GET", "/datasets/{dataset_id}/columns/{column}/date-analysis", {}),
            ("GET", "/datasets/{dataset_id}/validation", {}),
            ("GET", "/datasets/{dataset_id}/cross-column-validation", {}),
            ("POST", "/datasets/{dataset_id}/pipeline", {"json": SAMPLE_STEPS}),
            ("GET", "/datasets/{dataset_id}/pipeline", {}),
            ("POST", "/datasets/{dataset_id}/preview", {"json": SAMPLE_STEPS}),
            ("POST", "/datasets/{dataset_id}/apply", {}),
            ("GET", "/datasets/{dataset_id}/download-cleaned", {"params": {"format": "csv"}}),
            ("GET", "/datasets/{dataset_id}/chart-data", {"params": {"chart_type": "bar", "x": "name", "agg": "count"}}),
            ("POST", "/chat", {"json": {"message": "Summarize dataset", "dataset_id": dataset_id}}),
        ]

        # Cover every discovered dataset route even if a new GET /datasets/{dataset_id}/... route is added
        covered = {(m, p) for m, p, _ in route_calls}
        for route in _discover_dataset_routes():
            for method in sorted(route.methods or set()):
                if (method, route.path) not in covered:
                    route_calls.append((method, route.path, {}))

        # 2. Cold cache: Account B must get 403 on every route (including download-cleaned before /apply)
        app_main.DATASETS.clear()
        set_user(USER_B)
        cold_failures: list[tuple[str, str, int, str]] = []
        for method, path, kwargs in route_calls:
            res = _call_route(client, method, path, dataset_id, **kwargs)
            if res.status_code != 403:
                cold_failures.append((method, path, res.status_code, res.text[:200]))
        unauthorized_cached = dataset_id in app_main.DATASETS

        # 3. Account A exercises every route and warms both raw and cleaned DATASETS caches
        set_user(USER_A)
        # Before /apply, owner gets 404 on download-cleaned
        pre_dl = client.get(f"/datasets/{dataset_id}/download-cleaned", params={"format": "csv"})
        assert pre_dl.status_code == 404, pre_dl.text

        for method, path, kwargs in route_calls:
            res = _call_route(client, method, path, dataset_id, **kwargs)
            assert res.status_code == 200, f"Owner failed on {method} {path}: {res.status_code} {res.text}"

        assert dataset_id in app_main.DATASETS, "Owner load did not warm DATASETS cache"

        # Record cleaned storage path for cleanup
        db_gen = app.dependency_overrides[get_db]()
        db = next(db_gen)
        try:
            ds_row = db.query(Dataset).filter(Dataset.id == dataset_id).first()
            if ds_row and ds_row.cleaned_storage_path:
                created_storage_paths.append(ds_row.cleaned_storage_path)
        finally:
            try:
                next(db_gen)
            except StopIteration:
                pass

        # 4. Warm cache: Account B must get 403 on EVERY route
        set_user(USER_B)
        warm_failures: list[tuple[str, str, int, str]] = []
        for method, path, kwargs in route_calls:
            res = _call_route(client, method, path, dataset_id, **kwargs)
            if res.status_code != 403:
                warm_failures.append((method, path, res.status_code, res.text[:200]))

        assert not unauthorized_cached, "Unauthorized cold-cache call populated DATASETS"
        assert not cold_failures and not warm_failures, (
            f"Ownership bypass detected!\n"
            f"  Cold-cache non-403: {cold_failures}\n"
            f"  Warm-cache non-403: {warm_failures}"
        )

        # 5. Chat without dataset_id continues to work
        chat_no_ds = client.post("/chat", json={"message": "Hello"})
        assert chat_no_ds.status_code == 200, chat_no_ds.text

    finally:
        app_main.DATASETS.clear()
        storage = app_main.get_storage()
        base_dir = Path(
            getattr(storage, "base_dir", None)
            or getattr(storage, "root_dir", None)
            or (Path(__file__).resolve().parent.parent / "storage_data")
        )
        for rel_path in created_storage_paths:
            target = base_dir / rel_path
            if target.exists():
                target.unlink()
        if prev_user_override is not None:
            app.dependency_overrides[get_current_user] = prev_user_override
        else:
            app.dependency_overrides.pop(get_current_user, None)
