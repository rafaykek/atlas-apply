"""Documents (generated CVs / letters, versioned) and master CV versions (immutable uploads).

Files are only ever served from inside ``settings.data_dir`` (resolved path + parents check), so a
crafted ``files`` entry such as ``../../etc/passwd`` yields 404, never a file outside the data dir.
"""

from __future__ import annotations

import re
import secrets
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import quote

from fastapi import APIRouter, File, HTTPException, Request, UploadFile, status
from fastapi.responses import FileResponse, Response
from sqlalchemy import func, or_, select

from app.api.deps import DB, CurrentUser, OwnerUser, Paging, actor, client_ip
from app.config import get_settings
from app.core.activity import audit
from app.models import Application, ApplicationStatus, Document, DocumentStatus, MasterCVVersion
from app.orchestrator import kinds
from app.orchestrator.queue import enqueue
from app.profile.service import add_master_cv_version
from app.schemas.builders import document_detail, document_summary, master_cv_out
from app.schemas.common import Paged, like_pattern, split_csv
from app.schemas.entities import DocumentDetail, DocumentSummary, MasterCVList, MasterCVOut
from app.schemas.inputs import DocumentPatch

router = APIRouter(prefix="/api", tags=["documents"])

MAX_CV_BYTES = 5 * 1024 * 1024
MEDIA_TYPES = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "md": "text/markdown; charset=utf-8",
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
}
# Application states in which an edited document replaces the one attached to the application.
_REPOINT = {ApplicationStatus.DRAFTING, ApplicationStatus.NEEDS_REVIEW, ApplicationStatus.NEEDS_HUMAN,
            ApplicationStatus.PAUSED, ApplicationStatus.FAILED, ApplicationStatus.APPROVED}


# --- safe file serving (also used for submission evidence screenshots) ---------------------------------------------


def safe_data_path(rel: object) -> Path | None:
    """Resolve a stored path relative to the data dir; ``None`` unless it is an existing file inside it."""
    if not rel or not isinstance(rel, str):
        return None
    base = get_settings().data_dir.resolve()
    try:
        candidate = (base / rel).resolve()
    except (OSError, RuntimeError, ValueError):
        return None
    if base not in candidate.parents or not candidate.is_file():
        return None
    return candidate


def _filename(title: str, suffix: str) -> str:
    stem = re.sub(r"[^A-Za-z0-9 ._()-]+", "", title).strip(" .")[:120] or "document"
    return f"{stem}{suffix}"


def _disposition(kind: str, filename: str) -> str:
    ascii_name = filename.encode("ascii", "ignore").decode() or "document"
    return f"{kind}; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename)}"


def _headers(inline: bool, filename: str) -> dict[str, str]:
    headers = {"Content-Disposition": _disposition("inline" if inline else "attachment", filename),
               "Cache-Control": "private, no-store"}
    if inline:
        headers["X-Frame-Options"] = "SAMEORIGIN"  # the SPA previews PDFs in an iframe (default is DENY)
    return headers


def file_response(path: Path, *, filename: str, inline: bool) -> FileResponse:
    media_type = MEDIA_TYPES.get(path.suffix.lower().lstrip("."), "application/octet-stream")
    return FileResponse(path, media_type=media_type, headers=_headers(inline, filename))


# --- documents --------------------------------------------------------------------------------------------------------


def get_document(db: DB, document_id: int) -> Document:
    doc = db.get(Document, document_id)
    if doc is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Document not found")
    return doc


@router.get("/documents", response_model=Paged[DocumentSummary])
def list_documents(
    db: DB,
    user: CurrentUser,
    paging: Paging,
    kind: str | None = None,
    application_id: int | None = None,
    job_id: int | None = None,
    q: str | None = None,
) -> Paged[DocumentSummary]:
    conds = []
    if kinds_ := split_csv(kind):
        conds.append(Document.kind.in_(kinds_))
    if application_id is not None:
        conds.append(Document.application_id == application_id)
    if job_id is not None:
        conds.append(Document.job_id == job_id)
    if q and q.strip():
        pattern = like_pattern(q)
        conds.append(or_(Document.title.ilike(pattern, escape="\\"), Document.text.ilike(pattern, escape="\\")))
    total = db.scalar(select(func.count(Document.id)).where(*conds)) or 0
    rows = db.scalars(
        select(Document).where(*conds).order_by(Document.created_at.desc(), Document.id.desc())
        .offset(paging.offset).limit(paging.page_size)
    ).all()
    return Paged[DocumentSummary](items=[document_summary(d) for d in rows], total=total, page=paging.page,
                                  page_size=paging.page_size)


@router.get("/documents/{document_id}", response_model=DocumentDetail)
def get_document_detail(document_id: int, db: DB, user: CurrentUser) -> DocumentDetail:
    return document_detail(get_document(db, document_id))


@router.get("/documents/{document_id}/file")
def document_file(
    document_id: int,
    db: DB,
    user: CurrentUser,
    format: Literal["pdf", "docx", "md"] | None = None,  # noqa: A002 - contract name
    inline: bool = False,
) -> Response:
    doc = get_document(db, document_id)
    files = doc.files if isinstance(doc.files, dict) else {}
    fmt = format or next((f for f in ("pdf", "docx", "md") if files.get(f)), "md")
    name = _filename(f"{doc.title} (v{doc.version})", f".{fmt}")
    path = safe_data_path(files.get(fmt))
    if path is not None:
        return FileResponse(path, media_type=MEDIA_TYPES[fmt], headers=_headers(inline, name))
    if fmt == "md" and not files.get("md") and (doc.text or "").strip():
        return Response(doc.text, media_type=MEDIA_TYPES["md"], headers=_headers(inline, name))
    raise HTTPException(status.HTTP_404_NOT_FOUND, f"No {fmt} file for this document")


@router.patch("/documents/{document_id}", response_model=DocumentDetail)
def patch_document(document_id: int, body: DocumentPatch, request: Request, db: DB, user: OwnerUser) -> DocumentDetail:
    doc = get_document(db, document_id)
    sent = body.model_fields_set
    content_changed = ("text" in sent and body.text is not None and body.text != doc.text) or (
        "content" in sent and body.content is not None and body.content != doc.content
    )
    result = doc
    if content_changed:
        if doc.status == DocumentStatus.SUPERSEDED:
            raise HTTPException(status.HTTP_409_CONFLICT, "This version was superseded; edit the latest version")
        app = db.get(Application, doc.application_id) if doc.application_id else None
        if app is not None and app.status == ApplicationStatus.SUBMITTING:
            raise HTTPException(status.HTTP_409_CONFLICT, "The application is being submitted; try again shortly")
        result = Document(
            kind=doc.kind, title=doc.title, status=DocumentStatus.DRAFT.value, version=doc.version + 1, parent_id=doc.id,
            application_id=doc.application_id, job_id=doc.job_id, company_id=doc.company_id,
            master_cv_version_id=doc.master_cv_version_id,
            content=body.content if body.content is not None else doc.content,
            text=body.text if body.text is not None else doc.text,
            changes=[{"section": None, "item_id": None, "change": "Edited by user", "reason": "manual edit"}],
            files={}, generated_by="user", model=None,
        )
        db.add(result)
        doc.status = DocumentStatus.SUPERSEDED.value
        db.flush()
        if app is not None and app.status in _REPOINT:
            if app.cv_document_id == doc.id:
                app.cv_document_id = result.id
            if app.cover_letter_document_id == doc.id:
                app.cover_letter_document_id = result.id
            if app.status == ApplicationStatus.APPROVED:  # approval covered the previous text
                from app.api.applications import cancel_queued_submit

                app.status = ApplicationStatus.NEEDS_REVIEW.value
                app.status_reason = "Document edited after approval; please re-approve"
                cancel_queued_submit(db, app.id)
        enqueue(kinds.QA_DOCUMENT, {"document_id": result.id}, dedupe_key=f"qa-document:{result.id}",
                entity_type="document", entity_id=result.id, title=f"Checking edited {doc.title}"[:300], db=db)
        audit(actor(user), "document.edited", "document", result.id, {"parent_id": doc.id, "version": result.version},
              client_ip(request), db=db)
    if "status" in sent and body.status and body.status != result.status:
        audit(actor(user), "document.status_changed", "document", result.id,
              {"from": result.status, "to": body.status}, client_ip(request), db=db)
        result.status = body.status
    db.commit()
    return document_detail(result)


# --- master CV ------------------------------------------------------------------------------------------------------------


@router.get("/master-cv", response_model=MasterCVList)
def list_master_cv(db: DB, user: CurrentUser) -> MasterCVList:
    versions = [master_cv_out(v) for v in db.scalars(select(MasterCVVersion).order_by(MasterCVVersion.version_no.desc()))]
    return MasterCVList(current=next((v for v in versions if v.is_current), None), versions=versions)


@router.post("/master-cv", response_model=MasterCVOut)
def upload_master_cv(file: Annotated[UploadFile, File()], request: Request, db: DB, user: OwnerUser) -> MasterCVOut:
    data = file.file.read(MAX_CV_BYTES + 1)
    if len(data) > MAX_CV_BYTES:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "The CV must be a PDF of at most 5 MB")
    if b"%PDF-" not in data[:1024]:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "The uploaded file is not a PDF")
    original = Path((file.filename or "master_cv.pdf").replace("\\", "/")).name[:300] or "master_cv.pdf"
    tmp_dir = get_settings().candidate_dir / "uploads"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    tmp = tmp_dir / f"upload-{secrets.token_hex(8)}.pdf"
    tmp.write_bytes(data)
    try:
        # structured=None: the knowledge base keeps the current CV until the ingest task has parsed and
        # (after confirmation) adopted the new version. Previous versions are never modified.
        version = add_master_cv_version(db, tmp, structured=None, original_filename=original,
                                        created_by=actor(user), notes="Uploaded from the dashboard")
    except Exception:  # noqa: BLE001 - pypdf raises a variety of errors on broken files
        db.rollback()
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Could not read the PDF") from None
    finally:
        tmp.unlink(missing_ok=True)
    enqueue(kinds.PROFILE_INGEST_CV, {"master_cv_version_id": version.id}, dedupe_key=f"ingest-cv:{version.id}",
            entity_type="master_cv", entity_id=version.id, title=f"Reading master CV v{version.version_no}", db=db)
    audit(actor(user), "master_cv.uploaded", "master_cv", version.id,
          {"version_no": version.version_no, "bytes": len(data)}, client_ip(request), db=db)
    db.commit()
    return master_cv_out(version)


@router.get("/master-cv/{version_id}/file")
def master_cv_file(version_id: int, db: DB, user: CurrentUser, inline: bool = False) -> Response:
    version = db.get(MasterCVVersion, version_id)
    path = safe_data_path(version.file_path) if version else None
    if version is None or path is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Master CV file not found")
    name = _filename(f"Master CV v{version.version_no}", path.suffix or ".pdf")
    return file_response(path, filename=name, inline=inline)
