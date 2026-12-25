"""RepoMind HTTP surface. All reads and writes (including event streams) are tenant scoped."""

from __future__ import annotations

import asyncio
import io
import json
import mimetypes
import re
import secrets
import threading
import zipfile
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

from fastapi import (
    Depends,
    FastAPI,
    File,
    Form,
    Header,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
)
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StringConstraints
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from . import (
    __version__,
    attempts,
    call_impact,
    change_gate,
    context_api,
    context_coverage,
    dependency_delta,
    derivations,
    discussions,
    evidence_api,
    impact,
    inbox,
    indexer,
    insights,
    intake,
    lifecycle,
    local_models,
    proposal,
    quota,
    references,
    rehearsal,
    revisions,
    test_changes,
)
from .compare_routes import build_router
from .config import Config, Principal
from .context_scope import MAX_PINNED_FILES
from .flow import execute
from .handoff import package
from .sample import SAMPLE_FILES, SAMPLE_PROMPT
from .snapshots import digest
from .store import Base, Repo, Task, Trace, append, open_store, utc
from .worker import loop


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


ExactPath = Annotated[
    str,
    StringConstraints(
        strict=True, strip_whitespace=False, min_length=1, max_length=indexer.MAX_PATH
    ),
]


class ContextPreview(Input):
    repo_id: str = Field(min_length=1, max_length=32)
    prompt: str = Field(min_length=5, max_length=1500)
    excluded_paths: list[ExactPath] = Field(default_factory=list, max_length=indexer.MAX_FILES)
    pinned_paths: list[ExactPath] = Field(default_factory=list, max_length=MAX_PINNED_FILES)


class CoverageRequest(ContextPreview):
    context_digest: str = Field(pattern=r"^[0-9a-f]{64}$")


class NewTask(ContextPreview):
    mode: Literal["demo", "remote"]
    context_digest: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    confirm_remote: StrictBool = False


class Revise(NewTask):
    mode: Literal["remote"]
    rejection_digest: str = Field(pattern=r"^[0-9a-f]{64}$")


class SearchDiagnostics(Input):
    query: str = Field(min_length=1, max_length=1500)
    mode: Literal["full", "lexical", "body", "identifier"] = "full"


class Cancellation(Input):
    reason: str = Field(default="", max_length=240)


class Retry(Input):
    confirm_remote: StrictBool = False


class Decision(Input):
    decision: Literal["approve", "reject"]
    thread_revision: int | None = Field(default=None, strict=True, ge=0, le=discussions.MAX_EVENTS)
    patch_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    comment: str = Field(min_length=1, max_length=500)


def seed(config, sessions):
    rid = digest({"demo": SAMPLE_FILES, "prompt": SAMPLE_PROMPT, "schema": 2})[:32]
    with sessions.begin() as db:
        if db.get(Repo, rid):
            return
    try:
        with sessions.begin() as db:
            repo = Repo(
                id=rid,
                workspace="Studio",
                name="orbit-shop",
                files=SAMPLE_FILES,
                revision=digest(SAMPLE_FILES),
                graph=indexer.build_index(SAMPLE_FILES),
                sample=True,
            )
            db.add(repo)
            db.flush()
            task = Task(
                repo_id=rid,
                workspace="Studio",
                requested_by="Alex",
                prompt=SAMPLE_PROMPT,
                mode="demo",
                status="running",
                idem="seed-" + rid,
            )
            db.add(task)
            db.flush()
            append(db, task, "queued", "内置样例已就绪")

            def emit(kind, msg, paths=(), *, evidence=None, **fields):
                for k, v in fields.items():
                    setattr(task, k, v)
                append(db, task, kind, msg, paths, evidence=evidence)

            execute(config, task, repo, emit)
    except IntegrityError:
        # Concurrent API cold starts may attempt the same deterministic sample id.
        with sessions.begin() as db:
            if not db.get(Repo, rid):
                raise


def authorize(p: Principal, role: str):
    if p.role != role:
        raise HTTPException(403, "当前身份无此操作权限")


def owned(db, model, ident, p):
    item = db.scalar(select(model).where(model.id == ident, model.workspace == p.workspace))
    if item is None:
        raise HTTPException(404, "记录不存在")
    return item


def create_local_app() -> FastAPI:
    """Only the single-process, loopback launcher opts in to desktop settings."""
    cfg = Config.load()
    if not cfg.demo or not cfg.embedded:
        return create_app(cfg)
    return create_app(replace(cfg, key="", model="", base_url="", bearer=False), desktop=True)


def create_app(config: Config | None = None, *, desktop=False) -> FastAPI:
    cfg = config or Config.load()
    local = local_models.LocalModels(cfg) if desktop else None

    def active():
        return local.current() if local else cfg

    gate_policy = cfg.gate_policy()
    engine, sessions = open_store(cfg.database)

    @asynccontextmanager
    async def lifespan(app):
        Base.metadata.create_all(engine)
        if cfg.demo:
            seed(cfg, sessions)
        stop = threading.Event()
        if cfg.embedded:
            thread = threading.Thread(
                target=loop,
                args=(cfg, sessions, stop),
                kwargs={"current_config": active} if local else {},
                daemon=True,
            )
            thread.start()
        try:
            yield
        finally:
            stop.set()
            if local:
                local.clear()
            if cfg.embedded:
                thread.join(timeout=2)
            engine.dispose()

    app = FastAPI(
        title="RepoMind",
        version=__version__,
        lifespan=lifespan,
        docs_url="/docs" if cfg.demo and not local else None,
        redoc_url=None,
    )
    app.state.sessions = sessions

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc: RequestValidationError):
        # Never echo patch text, malformed fields or header values from ingestion.
        if request.url.path in ("/api/intake", "/api/intake/preview"):
            return JSONResponse(
                {"detail": "请检查来源、说明、快照和补丁格式（最多 64 KiB）。"}, status_code=422
            )
        return await request_validation_exception_handler(request, exc)

    @app.middleware("http")
    async def boundary(request: Request, call_next):
        if local and not local_models.trusted(request):
            return JSONResponse({"detail": local_models.FORBIDDEN}, status_code=403)
        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            origin = request.headers.get("origin")
            try:
                same_origin = not origin or (
                    urlsplit(origin).netloc.lower() == request.headers.get("host", "").lower()
                )
            except ValueError:
                same_origin = False
            if not same_origin:
                return JSONResponse({"detail": "请求来源不匹配"}, status_code=403)
            size = request.headers.get("content-length", "")
            max_size = 16384
            if request.url.path == "/api/repos":
                max_size = indexer.MAX_ARCHIVE_BYTES + 65536
            elif (
                request.url.path
                in (
                    "/api/tasks",
                    "/api/intake/preview",
                    "/api/intake",
                    "/api/context/preview",
                    "/api/context/coverage",
                    "/api/context/rehearsal",
                )
                and request.headers.get("content-type", "").split(";")[0].strip().lower()
                == "application/json"
            ):
                # Escaped Unicode paths for up to 300 exclusions, not arbitrary attachments.
                max_size = 1024 * 1024
            if (
                not size.isdigit()
                or len(size) > 10
                or int(size) > max_size
                or "transfer-encoding" in request.headers
            ):
                return JSONResponse({"detail": "请求体过大或未声明长度"}, status_code=413)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        path = request.url.path
        if path == "/api" or path.startswith("/api/") or response.status_code >= 400:
            # Never cache a missing split chunk; a later deployment may restore it.
            response.headers["Cache-Control"] = "no-store"
        elif request.method in {"GET", "HEAD"}:
            # Vite names only. The app shell must revalidate so a reload discovers new chunks.
            versioned = re.fullmatch(r"/assets/[A-Za-z0-9_-]+-[A-Za-z0-9_-]{8}\.(js|css)", path)
            response.headers["Cache-Control"] = (
                "public, max-age=31536000, immutable"
                if versioned and response.status_code in (200, 304)
                else "no-cache"
            )
        return response

    def principal(authorization: str | None = Header(None), x_demo_role: str | None = Header(None)):
        if cfg.demo:
            reviewer = x_demo_role == "reviewer"
            return Principal(
                "Studio", "Morgan" if reviewer else "Alex", "reviewer" if reviewer else "developer"
            )
        if authorization and authorization.startswith("Bearer "):
            for token, person in cfg.keys.items():
                if secrets.compare_digest(authorization[7:].encode(), token.encode()):
                    return person
        raise HTTPException(401, "请输入有效的访问密钥")

    @app.get("/api/health")
    def health():
        with sessions() as db:
            db.execute(select(1))
        return {"status": "ok"}

    @app.get("/api/capabilities")
    def capabilities(p=Depends(principal)):
        """Negotiate by contract rather than model, provider or release string."""
        return intake.capabilities(gate_policy, can_submit=p.role == "developer")

    @app.get("/api/quota")
    def workspace_quota(p=Depends(principal)):
        with sessions() as db:
            return quota.snapshot(db, p.workspace, cfg.call_limit(p.workspace))

    @app.get("/api/session")
    def session(p=Depends(principal)):
        route = active()
        return dict(
            workspace=p.workspace,
            actor=p.actor,
            role=p.role,
            demo=cfg.demo,
            remote_enabled=route.remote,
            model=route.model if route.remote else None,
            **({"local_models": True} if local and p.role == "developer" else {}),
            verification_enabled=cfg.verify_sample,
        )

    @app.get("/api/repos")
    def repos(p=Depends(principal)):
        with sessions() as db:
            # Project only catalog metadata. A list request must not deserialize the
            # entire term index or source contents of up to 100 repositories.
            rows = db.execute(
                derivations.catalog(p.workspace).order_by(Repo.created_at.desc()).limit(100)
            )
            return [dict(row) for row in rows.mappings()]

    @app.post("/api/repos", status_code=201)
    def upload(
        file: UploadFile = File(),
        name: str | None = Form(None, max_length=90),
        p=Depends(principal),
    ):
        authorize(p, "developer")
        label = (name or Path(file.filename or "source.zip").stem).strip()[:90] or "source"
        data = file.file.read(indexer.MAX_ARCHIVE_BYTES + 1)
        try:
            files = indexer.ingest(data)
            graph = indexer.build_index(files)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        with sessions.begin() as db:
            repo = Repo(
                workspace=p.workspace, name=label, files=files, graph=graph, revision=digest(files)
            )
            db.add(repo)
            db.flush()
            return repo.public()

    @app.get("/api/repos/{rid}/source")
    def source(rid: str, path: str = Query(max_length=240), p=Depends(principal)):
        with sessions() as db:
            repo = owned(db, Repo, rid, p)
            if path not in repo.files:
                raise HTTPException(404, "文件不存在")
            return {"path": path, "content": repo.files[path]}

    @app.get("/api/repos/{rid}/search")
    def search(rid: str, q: str = Query(min_length=1, max_length=1500), p=Depends(principal)):
        with sessions() as db:
            r = owned(db, Repo, rid, p)
            return indexer.search(r.files, r.graph, q)

    @app.post("/api/repos/{rid}/search/diagnose")
    def diagnose(rid: str, data: SearchDiagnostics, p=Depends(principal)):
        with sessions() as db:
            repo = owned(db, Repo, rid, p)
            return indexer.diagnose(repo.files, repo.graph, data.query, data.mode, limit=8)

    def impact_graph(db, rid, p):
        # The graph endpoints never load source blobs or the internal term index.
        view = (
            db.execute(
                select(
                    Repo.graph["files"].label("files"), Repo.graph["edges"].label("edges")
                ).where(Repo.id == rid, Repo.workspace == p.workspace)
            )
            .mappings()
            .one_or_none()
        )
        if view is None:
            raise HTTPException(404, "仓库不存在")
        try:
            dependency_delta.adjacency(view["files"], view["edges"])
            if any(not isinstance(row["language"], str) for row in view["files"]):
                raise ValueError
        except (KeyError, TypeError, ValueError):
            raise HTTPException(409, "基线依赖图记录不完整，无法核对影响范围。") from None
        return dict(view)

    @app.get("/api/repos/{rid}/impact", response_model=impact.Impact)
    def repo_impact(
        rid: str, path: str = Query(min_length=1, max_length=220), p=Depends(principal)
    ):
        with sessions() as db:
            graph = impact_graph(db, rid, p)
        try:
            return impact.analyze(graph, [path])
        except ValueError:
            raise HTTPException(404, "文件不存在") from None

    @app.get("/api/tasks/{tid}/impact", response_model=impact.Impact)
    def task_impact(tid: str, p=Depends(principal)):
        with sessions() as db:
            row = db.execute(
                select(Task.repo_id, Task.diff).where(Task.id == tid, Task.workspace == p.workspace)
            ).one_or_none()
            if row is None:
                raise HTTPException(404, "任务不存在")
            if not row.diff:
                raise HTTPException(409, "该任务尚无可分析的补丁")
            graph = impact_graph(db, row.repo_id, p)
        try:
            return impact.for_patch(graph, row.diff)
        except ValueError:
            raise HTTPException(409, "补丁与基线快照不一致，无法分析") from None

    @app.get("/api/tasks/{tid}/gate")
    def reassess_change(tid: str, p=Depends(principal)):
        # The historical intake receipt is immutable. This route evaluates
        # the current policy for an existing proposal regardless of origin.
        with sessions() as db:
            prepared = proposal.prepare(db, owned(db, Task, tid, p))
        try:
            return change_gate.assess(prepared.before, prepared.after, policy=gate_policy)
        except (ValueError, RecursionError, OverflowError, SyntaxError):
            raise HTTPException(409, "无法完整评估此变更，请核对提案与基线。") from None

    @app.get("/api/tasks/{tid}/call-impact", response_model=call_impact.CallImpact)
    def task_call_impact(tid: str, p=Depends(principal)):
        with sessions() as db:
            prepared = proposal.prepare(db, owned(db, Task, tid, p))
        return call_impact.analyze(prepared)

    @app.get("/api/tasks/{tid}/test-changes", response_model=test_changes.TestChanges)
    def task_test_changes(tid: str, p=Depends(principal)):
        with sessions() as db:
            prepared = proposal.prepare(db, owned(db, Task, tid, p))
        return test_changes.analyze(prepared)

    @app.get("/api/tasks/{tid}/dependencies", response_model=proposal.ProposalDependencies)
    def task_dependencies(tid: str, p=Depends(principal)):
        with sessions() as db:
            prepared = proposal.prepare(db, owned(db, Task, tid, p))
        return proposal.analyze(prepared)

    @app.get("/api/repos/{rid}/archive")
    def archive(rid: str, p=Depends(principal)):
        out = io.BytesIO()
        with sessions() as db:
            repo = owned(db, Repo, rid, p)
            with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
                for path, value in sorted(repo.files.items()):
                    z.writestr(path, value.encode())
            return Response(
                out.getvalue(),
                media_type="application/zip",
                headers={"Content-Disposition": f'attachment; filename="snapshot-{repo.id}.zip"'},
            )

    @app.post("/api/intake", status_code=201)
    def submit_external(
        data: intake.Submit,
        idempotency_key: str = Header(pattern=r"^[A-Za-z0-9_.-]{8,96}$"),
        p=Depends(principal),
    ):
        authorize(p, "developer")
        return intake.submit(sessions, p, idempotency_key, data, policy=gate_policy)

    @app.post("/api/intake/preview")
    def inspect_external(data: intake.Preview, p=Depends(principal)):
        authorize(p, "developer")
        with sessions() as db:
            return intake.preview(owned(db, Repo, data.repo_id, p), p, data, policy=gate_policy)

    @app.post("/api/context/preview")
    def preview(data: ContextPreview, p=Depends(principal)):
        authorize(p, "developer")
        with sessions() as db:
            return context_api.preview(db, active(), p, data)

    def verified_preview(data, p):
        authorize(p, "developer")
        with sessions() as db:
            prepared = context_api.prepare_preview(db, active(), p, data)
        if prepared.preview["digest"] != data.context_digest:
            raise HTTPException(409, "外发预览已变化，请先重新预览。")
        return prepared

    @app.post("/api/context/coverage", response_model=context_coverage.Report)
    def coverage(data: CoverageRequest, p=Depends(principal)):
        return context_coverage.report(verified_preview(data, p), data.prompt)

    @app.post("/api/context/rehearsal", response_model=rehearsal.RehearsalReport)
    def rehearse(data: CoverageRequest, p=Depends(principal)):
        return rehearsal.report(verified_preview(data, p), data.prompt)

    @app.get("/api/tasks/{tid}/intake")
    def external_record(tid: str, p=Depends(principal)):
        with sessions() as db:
            task = owned(db, Task, tid, p)
            if task.mode != "external":
                raise HTTPException(409, "仅外部提案具有导入收据")
            return intake.inspect(db, task, owned(db, Repo, task.repo_id, p))

    @app.get("/api/tasks/{tid}/attempts", response_model=attempts.AttemptReport)
    def task_attempts(tid: str, p=Depends(principal)):
        with sessions() as db:
            return attempts.report(db, owned(db, Task, tid, p))

    @app.get("/api/tasks/{tid}/evidence")
    def task_evidence(tid: str, p=Depends(principal)):
        with sessions() as db:
            return evidence_api.report(db, owned(db, Task, tid, p))

    @app.get("/api/tasks/{tid}/references", response_model=references.TaskReferences)
    def task_references(tid: str, p=Depends(principal)):
        with sessions() as db:
            return evidence_api.report(db, owned(db, Task, tid, p), with_references=True)

    @app.get("/api/tasks/{tid}/context")
    def context(tid: str, p=Depends(principal)):
        with sessions() as db:
            return context_api.historical(db, owned(db, Task, tid, p))

    @app.get("/api/tasks")
    def tasks(p=Depends(principal)):
        with sessions() as db:
            rows = db.scalars(
                select(Task)
                .where(Task.workspace == p.workspace)
                .order_by(Task.created_at.desc())
                .limit(100)
            )
            return lifecycle.task_views(db, rows)

    @app.get("/api/tasks/{tid}")
    def get(tid: str, p=Depends(principal)):
        with sessions() as db:
            return lifecycle.task_view(db, owned(db, Task, tid, p))

    @app.post("/api/tasks", status_code=202)
    def create(
        data: NewTask,
        idempotency_key: str = Header(pattern=r"^[A-Za-z0-9_.-]{8,96}$"),
        p=Depends(principal),
    ):
        authorize(p, "developer")
        return lifecycle.submit(sessions, active(), p, idempotency_key, data=data)

    @app.post("/api/tasks/{tid}/cancel")
    def cancel(tid: str, data: Cancellation = Cancellation(), p=Depends(principal)):
        authorize(p, "developer")
        return lifecycle.cancel(sessions, tid, p, data.reason)

    @app.post("/api/tasks/{tid}/retry", status_code=202)
    def retry(
        tid: str,
        data: Retry,
        idempotency_key: str = Header(pattern=r"^[A-Za-z0-9_.-]{8,96}$"),
        p=Depends(principal),
    ):
        authorize(p, "developer")
        return lifecycle.submit(
            sessions, active(), p, idempotency_key, retry_of=tid, confirm_remote=data.confirm_remote
        )

    @app.post("/api/tasks/{tid}/revise", status_code=202)
    def revise(
        tid: str,
        data: Revise,
        idempotency_key: str = Header(pattern=r"^[A-Za-z0-9_.-]{8,96}$"),
        p=Depends(principal),
    ):
        authorize(p, "developer")
        return lifecycle.submit(sessions, active(), p, idempotency_key, data=data, revision_of=tid)

    @app.get("/api/tasks/{tid}/revision/diff")
    def revision_diff(tid: str, p=Depends(principal)):
        with sessions() as db:
            return revisions.compare(db, owned(db, Task, tid, p))

    @app.post("/api/tasks/{tid}/review")
    def review(tid: str, data: Decision, p=Depends(principal)):
        authorize(p, "reviewer")
        with sessions.begin() as db:
            current = discussions.lock_pending(db, p, tid)
            if current.requested_by == p.actor:
                raise HTTPException(403, "发起人不能审批自己的任务")
            if data.decision == "approve" and (
                not current.diff
                or not current.checks
                or any(c["status"] == "failed" for c in current.checks)
            ):
                raise HTTPException(409, "没有可批准的有效补丁")
            binding = {}
            if data.decision == "approve":
                binding = discussions.approval(db, current, data.thread_revision, data.patch_sha256)
                declaration = context_api.patch_receipt(
                    db, current, reassess=True, policy=gate_policy
                )
                if current.mode == "external":
                    binding["intake_digest"] = digest(declaration)
                binding["handoff_version"] = 2
                binding["base_revision"] = db.scalar(
                    select(Repo.revision).where(
                        Repo.workspace == p.workspace, Repo.id == current.repo_id
                    )
                )
                try:
                    impact.for_patch(impact_graph(db, current.repo_id, p), current.diff)
                except ValueError:
                    raise HTTPException(409, "影响路径与基线不一致，无法批准") from None
            status = "approved" if data.decision == "approve" else "rejected"
            task = current
            task.status = status
            task.review = {
                "decision": data.decision,
                "comment": data.comment,
                "actor": p.actor,
                "at": utc(),
                **binding,
            }
            append(db, task, status, "评审通过，可导出补丁" if status == "approved" else "评审驳回")
            return lifecycle.task_view(db, task)

    @app.get("/api/tasks/{tid}/patch")
    def patch(tid: str, p=Depends(principal)):
        with sessions() as db:
            t = owned(db, Task, tid, p)
            if t.status != "approved":
                raise HTTPException(409, "请先通过独立评审")
            context_api.patch_receipt(db, t)
            discussions.export_summary(db, t)
            return Response(
                t.diff.encode(),
                media_type="text/x-diff",
                headers={"Content-Disposition": f'attachment; filename="repomind-{t.id}.patch"'},
            )

    @app.get("/api/tasks/{tid}/handoff")
    def handoff(tid: str, p=Depends(principal)):
        with sessions() as db:
            task = owned(db, Task, tid, p)
            if task.status != "approved":
                raise HTTPException(409, "请先通过独立评审")
            repo = owned(db, Repo, task.repo_id, p)
            try:
                bundle = package(
                    task,
                    repo,
                    receipt=context_api.patch_receipt(db, task, repo),
                    discussions=discussions.export_summary(db, task),
                )
            except ValueError:
                raise HTTPException(409, "变更与基线不一致，请重新生成任务") from None
            return Response(
                bundle,
                media_type="application/zip",
                headers={"Content-Disposition": f'attachment; filename="repomind-{task.id}.zip"'},
            )

    def poll(tid, p, cursor=0):
        with sessions() as db:
            t = owned(db, Task, tid, p)
            items = [
                item.public()
                for item in db.scalars(
                    select(Trace)
                    .where(Trace.task_id == tid, Trace.seq > cursor)
                    .order_by(Trace.seq)
                )
            ]
            return items, t.status not in ("queued", "running")

    @app.get("/api/tasks/{tid}/events")
    def events(tid: str, p=Depends(principal)):
        return poll(tid, p)[0]

    @app.get("/api/tasks/{tid}/stream")
    def stream(
        tid: str,
        after: int = Query(0, ge=0),
        last_event_id: int = Header(0, ge=0),
        p=Depends(principal),
    ):
        start = max(after, last_event_id)
        initial = poll(tid, p, start)

        async def generate():
            cursor = start
            items, finished = initial
            for i in range(300):
                for item in items:
                    cursor = item["seq"]
                    yield f"id: {cursor}\ndata: {json.dumps(item, ensure_ascii=False)}\n\n"
                if finished:
                    return
                if not i % 20:
                    yield ": keepalive\n\n"
                await asyncio.sleep(0.5)
                items, finished = await asyncio.to_thread(poll, tid, p, cursor)

        return StreamingResponse(
            generate(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"}
        )

    if local:
        app.include_router(local.router(principal))
    app.include_router(build_router(cfg, sessions, principal))
    app.include_router(inbox.build_router(local or cfg, sessions, principal))
    app.include_router(insights.build_router(cfg, sessions, principal))
    app.include_router(discussions.build_router(sessions, principal))
    app.include_router(derivations.build_router(sessions, principal))
    mimetypes.add_type("image/svg+xml", ".svg")
    dist = Path(__file__).resolve().parents[2] / "web" / "dist"
    if (dist / "index.html").is_file():
        app.mount("/", StaticFiles(directory=dist, html=True), name="app")
    return app
