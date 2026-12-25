"""Read-only comparison of two immutable snapshots; no AI requests, no patch release."""

from __future__ import annotations

from typing import Annotated, TypedDict

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from . import comparison, comparison_report, dependency_delta
from .config import Config
from .impact import Impact
from .indexer import build_index
from .sample import SAMPLE_FILES
from .snapshots import Snapshot, digest, example_files
from .store import Repo

RepoId = Annotated[str, Query(pattern=r"^[a-f0-9]{32}$")]


class Ref(TypedDict):
    id: str
    name: str
    revision: str


class Count(TypedDict):
    modified: int
    added: int
    deleted: int
    renamed: int
    unchanged: int


class Comparison(TypedDict):
    base: Ref
    head: Ref
    counts: Count
    changes: list[comparison.Change]
    before: Impact | None
    after: Impact | None
    tests: list[str]


class DependencyComparison(TypedDict):
    base: Ref
    head: Ref
    renamed: int
    added: dependency_delta.Delta
    removed: dependency_delta.Delta


class Diff(TypedDict):
    diff: str
    omitted: bool
    reason: str | None


def build_router(cfg: Config, sessions, principal):
    router = APIRouter(prefix="/api", tags=["snapshot comparison"])

    def pair(base: RepoId, head: RepoId, p=Depends(principal)):
        if base == head:
            raise HTTPException(422, "请选择两份不同的快照")
        # Both workspace filters are enforced by the same SELECT. Do not disclose which
        # side is absent, or materialize the lexical index for each selected snapshot.
        with sessions() as db:
            rows = db.execute(
                select(
                    Repo.id,
                    Repo.name,
                    Repo.revision,
                    Repo.files,
                    Repo.graph["files"].label("metadata"),
                    Repo.graph["edges"].label("edges"),
                ).where(Repo.workspace == p.workspace, Repo.id.in_((base, head)))
            )
            by_id = {
                row.id: Snapshot(
                    row.id,
                    row.name,
                    row.revision,
                    row.files,
                    {"files": row.metadata, "edges": row.edges},
                )
                for row in rows
            }
        if len(by_id) != 2:
            raise HTTPException(404, "至少一份快照不存在或不可访问")
        return by_id[base], by_id[head]

    @router.get("/compare", response_model=Comparison)
    def compare_selected(snapshots=Depends(pair)):
        return comparison.compare(*snapshots)

    @router.get("/compare/dependencies", response_model=DependencyComparison)
    def compare_dependencies(snapshots=Depends(pair)):
        try:
            return dependency_delta.compare(*snapshots)
        except (KeyError, TypeError, ValueError, RecursionError, OverflowError):
            raise HTTPException(409, "快照或导入图记录不一致，请重新核对快照。") from None

    @router.get("/compare/diff", response_model=Diff)
    def diff_selected(path: str = Query(min_length=1, max_length=220), snapshots=Depends(pair)):
        try:
            return comparison.file_diff(*snapshots, path)
        except KeyError:
            raise HTTPException(404, "未找到对应的文件变更") from None

    @router.get(
        "/compare/report",
        response_class=Response,
        responses={
            200: {
                "description": "Read-only comparison metadata (HTML, Markdown, JSON)",
                "content": {"application/zip": {"schema": {"type": "string", "format": "binary"}}},
            },
            404: {"description": "One or both snapshots unavailable in this workspace."},
        },
    )
    def export(snapshots=Depends(pair)):
        left, right = snapshots
        report = comparison_report.pack(comparison.compare(left, right))
        filename = f"comparison-{left.id[:8]}-{right.id[:8]}.zip"
        return Response(
            report,
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @router.post("/repos/{rid}/example")
    def create_example(rid: str, p=Depends(principal)):
        if not cfg.demo or p.role != "developer":
            raise HTTPException(403, "仅演示空间的开发者可以载入示例")
        with sessions() as db:
            source = db.scalar(
                select(Repo.files).where(
                    Repo.workspace == p.workspace, Repo.id == rid, Repo.sample.is_(True)
                )
            )
        if source != SAMPLE_FILES:
            raise HTTPException(404, "请选择内置的商城基线快照")
        files = example_files()
        revision = digest(files)
        ident = digest({"comparison_fixture": revision, "base": rid, "workspace": p.workspace})[:32]
        try:
            with sessions.begin() as db:
                row = db.scalar(select(Repo).where(Repo.workspace == p.workspace, Repo.id == ident))
                if row is None:
                    row = Repo(
                        id=ident,
                        workspace=p.workspace,
                        name="orbit-shop-v2",
                        revision=revision,
                        sample=False,
                        files=files,
                        graph=build_index(files),
                    )
                    db.add(row)
                    db.flush()
                return row.public()
        except IntegrityError:
            # Concurrent clicks share a deterministic identifier; only one insert wins.
            with sessions() as db:
                found = db.scalar(
                    select(Repo).where(
                        Repo.id == ident, Repo.workspace == p.workspace, Repo.revision == revision
                    )
                )
                if found is None:
                    raise
                return found.public()

    return router
