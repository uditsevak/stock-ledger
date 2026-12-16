"""Stock Ledger — local FastAPI app.

Run:  python main.py      (or start.bat / start.sh)
Open: http://localhost:8000 on this PC, http://<this-pc-ip>:8000 on phones.
"""
import configparser
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import shutil
import sqlite3
import threading
import time
from logging.handlers import RotatingFileHandler
from contextvars import ContextVar
from datetime import date, datetime, timedelta
from datetime import date as Date
from pathlib import Path
from typing import Optional

from fastapi import Body, Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field as PField, ValidationError, model_validator
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from sqlalchemy import delete, event, func
from sqlalchemy.engine import make_url
from sqlmodel import Session, SQLModel, create_engine, select

from models import (AuditLog, Entry, EntryType, Grade, Item, ItemType, LabourLot, LoginSession,
                    LotStatus, Material, Movement, Party, Perm, Role, Shape, User, Vendor, now)
from seed import seed

BASE = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("STOCK_DATA_DIR", BASE / "data"))
BACKUP_DIR = DATA_DIR / "backups"
LOG_DIR = DATA_DIR / "logs"
for _d in (DATA_DIR, BACKUP_DIR, LOG_DIR):
    _d.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA_DIR / "stock.db"

# Optional settings.ini next to this file (see settings.example.ini). Environment variables win.
SETTINGS = configparser.ConfigParser(interpolation=None)  # Windows paths may contain %
try:
    SETTINGS.read(BASE / "settings.ini", encoding="utf-8-sig")  # Notepad may save a BOM
except configparser.Error as _err:
    SETTINGS = configparser.ConfigParser(interpolation=None)
    _SETTINGS_ERROR = f"settings.ini could not be read, using defaults: {_err}"
else:
    _SETTINGS_ERROR = ""


def setting(section: str, key: str, env: str, default: str = "") -> str:
    return (os.environ.get(env) or SETTINGS.get(section, key, fallback=default)).strip()


OFFSITE_DIR = setting("backup", "offsite_dir", "STOCK_OFFSITE_DIR")  # e.g. a Google Drive / OneDrive folder

# The app often runs in the background with no window, so app events also go to data/logs/app.log.
log = logging.getLogger("stockledger")
if not log.handlers:
    log.setLevel(logging.INFO)
    _fh = RotatingFileHandler(LOG_DIR / "app.log", maxBytes=1_000_000, backupCount=5, encoding="utf-8")
    _fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(_fh)
    log.addHandler(logging.StreamHandler())
if _SETTINGS_ERROR:
    log.error(_SETTINGS_ERROR)

DATABASE_URL = os.environ.get("DATABASE_URL")
if os.environ.get("RENDER") and not (DATABASE_URL or "").strip():
    raise RuntimeError("Set DATABASE_URL to the Neon PostgreSQL connection string in Render's Environment settings.")
if DATABASE_URL is not None:
    url = make_url(DATABASE_URL.strip())
    if url.drivername not in {"postgres", "postgresql", "postgresql+psycopg"}:
        raise ValueError("DATABASE_URL must be a PostgreSQL connection string")
    engine = create_engine(url.set(drivername="postgresql+psycopg"), pool_pre_ping=True,
                           connect_args={"prepare_threshold": None})
else:
    engine = create_engine(f"sqlite:///{DB_PATH}", connect_args={"check_same_thread": False})

    @event.listens_for(engine, "connect")
    def _sqlite_pragmas(dbapi_conn, _):
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA journal_mode=WAL")
        cur.close()


EPS = 1e-6
WRITE_LOCK = threading.Lock()  # two editors: serialise writes so stock checks can't race


# ---------------------------------------------------------------- auth

COOKIE = "sl_session"
SESSION_DAYS = 30
MIN_PASSWORD = 4
MAX_FAILS, LOCK_SECONDS = 5, 300
# ponytail: in-memory lockout, resets on restart; fine for a single server process
FAILS: dict = {}  # user_id or "setup" -> (failed tries, locked until epoch secs)
SETUP_CODE: Optional[str] = None  # one-time code for first-run setup, printed in the server window
OWNER_ONLY_READS = ("/api/backup", "/api/users")  # backup holds password hashes
CURRENT_USER: ContextVar[Optional[int]] = ContextVar("current_user", default=None)


def hash_pw(pw: str) -> str:
    salt = os.urandom(16)
    return f"scrypt${salt.hex()}${hashlib.scrypt(pw.encode(), salt=salt, n=2**14, r=8, p=1).hex()}"


def check_pw(pw: str, stored: str) -> bool:
    try:
        _, salt, digest = stored.split("$")
        got = hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1).hex()
    except ValueError:
        return False
    return hmac.compare_digest(got, digest)


def check_lock(key):
    _, until = FAILS.get(key, (0, 0.0))
    if time.time() < until:
        bad(f"Too many wrong tries. Wait {int((until - time.time()) // 60) + 1} min and try again.", 429)


def record_fail(key):
    fails = FAILS.get(key, (0, 0.0))[0] + 1
    FAILS[key] = (0, time.time() + LOCK_SECONDS) if fails >= MAX_FAILS else (fails, 0.0)


def ensure_setup_code():
    """While no user exists, setup needs a code that only someone at the server can see."""
    global SETUP_CODE
    with Session(engine) as s:
        if s.exec(select(User)).first():
            SETUP_CODE = None
            return
    if not SETUP_CODE:
        SETUP_CODE = secrets.token_hex(3).upper()
        log.warning(f"First-time setup code: {SETUP_CODE}  (type it on the setup screen to create the owner)")


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def user_for_token(s: Session, token: Optional[str]) -> Optional[User]:
    if not token:
        return None
    return s.exec(select(User).join(LoginSession, LoginSession.user_id == User.id)
                  .where(LoginSession.token_hash == token_hash(token),
                         LoginSession.created_at >= datetime.now() - timedelta(days=SESSION_DAYS),
                         User.active.is_(True))).first()


def session_user(token: Optional[str]) -> Optional[User]:
    with Session(engine) as s:
        return user_for_token(s, token)


NO_PERM = {
    Perm.WRITE: "You can't add or change entries. Ask the owner to give you that permission.",
    Perm.DELETE: "You can't delete entries. Ask someone who is allowed to delete.",
    Perm.MASTERS: "You can't change materials, types, grades or vendors. Ask the owner.",
    Perm.OWNER: "Only the owner can do this.",
}


def needed_perms(method: str, path: str) -> tuple:
    """Permissions that allow this request (any one is enough). () = any logged-in user."""
    if method in ("GET", "HEAD"):
        return (Perm.OWNER,) if path.startswith(OWNER_ONLY_READS) else ()
    if path.startswith("/api/entries"):
        return (Perm.DELETE,) if method == "DELETE" else (Perm.WRITE,)
    if path.startswith("/api/parties"):  # added from the entry screens
        return (Perm.WRITE, Perm.MASTERS)
    if path.startswith(("/api/materials", "/api/shapes", "/api/grades", "/api/vendors")):
        return (Perm.MASTERS,)
    return (Perm.OWNER,)  # users, and anything added later until someone decides otherwise


async def require_login(request: Request):
    """Runs before every route. /api/auth/* is open; the rest needs a login, and anything beyond
    looking needs the matching permission (see needed_perms). Permissions are read fresh on every
    request, so a change by the owner applies at once."""
    path = request.url.path
    if not path.startswith("/api/") or path.startswith("/api/auth/"):
        return
    u = await run_in_threadpool(session_user, request.cookies.get(COOKIE))
    if not u:
        bad("Please log in.", 401)
    need = needed_perms(request.method, path)
    if need and not any(getattr(u, p) for p in need):
        bad(NO_PERM[need[0]], 403)
    CURRENT_USER.set(u.id)  # audit() reads this


app = FastAPI(title="Stock Ledger", dependencies=[Depends(require_login)],
              docs_url=None, redoc_url=None, openapi_url=None)  # no public map of the API

SECURITY_HEADERS = {
    # Alpine.js evaluates its x- attributes, hence 'unsafe-eval'. Nothing loads from other sites.
    "Content-Security-Policy": "default-src 'self'; script-src 'self' 'unsafe-eval'; "
                               "style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
                               "frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
}


@app.middleware("http")
async def security_headers(request: Request, call_next):
    resp = await call_next(request)
    resp.headers.update(SECURITY_HEADERS)
    if request.url.path.startswith("/api/"):
        resp.headers["Cache-Control"] = "no-store"  # don't leave stock data in the browser cache
    else:
        # The app's own files: always ask the server if they changed (a cheap 304 when not), so after an
        # update no browser runs an old app.js against the new index.html. Without this, browsers
        # (Safari especially) guess how long to keep them.
        resp.headers.setdefault("Cache-Control", "no-cache")
    return resp


# ---------------------------------------------------------------- helpers

def get_session():
    with Session(engine) as session:
        yield session  # nothing is committed unless an endpoint calls commit()


def q3(x: float) -> float:
    return round(float(x) + 0.0, 3)


def bad(msg: str, code: int = 400):
    raise HTTPException(status_code=code, detail=msg)


def fmt(x: float) -> str:
    x = q3(x)
    return f"{x:,.3f}".rstrip("0").rstrip(".")


def check_date(d: date):
    if d > date.today():
        bad("Date can't be in the future.")


def clean_size(raw: str) -> tuple:
    """("12 mm", "12mm"): what to show, and what to match on so "12 MM" and "12mm" are one line."""
    show = " ".join((raw or "").split())
    return show, re.sub(r"\s+", "", show.lower()).replace("×", "x").replace("*", "x")


def _is(col, val):
    return col.is_(None) if val is None else col == val


STAGE_NAMES = {ItemType.RAW: "Raw", ItemType.FG: "Finished"}


def item_label(mat: Material, shape: Optional[Shape], grade: Optional[Grade], size: str, typ: str) -> str:
    head = f"{mat.name} {shape.name}" if shape else mat.name
    name = " · ".join([head] + [x for x in (grade.name if grade else "", size) if x])
    return f"{name} ({STAGE_NAMES[typ]})" if typ in STAGE_NAMES else name


def item_spec(it: Item) -> dict:
    return {"material_id": it.material_id, "shape_id": it.shape_id, "grade_id": it.grade_id, "size": it.size,
            "stage": it.type if it.type in ItemType.STAGES else None}


def resolve_item(s: Session, sp, what="material") -> Item:
    """Find the stock line for Stage + Material + Type + Grade + Size, or make it. Scrap is material only."""
    mat = s.get(Material, sp.material_id) if sp and sp.material_id else None
    if not mat:
        bad(f"Select {what}.")
    shape = grade = None
    size = key = ""
    typ = ItemType.SCRAP
    if not mat.is_scrap:
        typ = sp.stage
        if typ not in ItemType.STAGES:
            bad(f"Select Raw or Finished for {mat.name}.")
        shape = s.get(Shape, sp.shape_id) if sp.shape_id else None
        if not shape:
            bad(f"Select type (tube, rod, sheet or strip) for {mat.name}.")
        grade = s.get(Grade, sp.grade_id) if sp.grade_id else None
        if grade and grade.material_id != mat.id:
            bad(f"{grade.name} is not a {mat.name} grade. Select the grade again.")
        if not grade and s.exec(select(Grade).where(Grade.material_id == mat.id)).first():
            bad(f"Select {mat.name} grade.")
        size, key = clean_size(sp.size)
    it = s.exec(select(Item).where(Item.material_id == mat.id, _is(Item.shape_id, shape and shape.id),
                                   _is(Item.grade_id, grade and grade.id), Item.size_key == key,
                                   Item.type == typ)).first()
    if not it:
        it = Item(material_id=mat.id, shape_id=shape and shape.id, grade_id=grade and grade.id,
                  size=size, size_key=key, type=typ, name=item_label(mat, shape, grade, size, typ))
        s.add(it)
        s.flush()
    return it


def refresh_item_names(s: Session):
    """After a material, type or grade is renamed, so stock lines show the new name."""
    mats, shapes, grades = ({r.id: r for r in s.exec(select(t)).all()} for t in (Material, Shape, Grade))
    for it in s.exec(select(Item)).all():
        name = item_label(mats[it.material_id], shapes.get(it.shape_id), grades.get(it.grade_id), it.size, it.type)
        if it.name != name:
            it.name = name
            s.add(it)


def move_received_to_finished(s: Session):
    """Before Raw/Finished existed, Labour In put metal back into the same (raw) line it was sent from.
    Move those receipts to the Finished line, so raw and processed stock are counted apart. Runs at startup;
    does nothing once done."""
    old = s.exec(select(Movement, Item).join(Item, Item.id == Movement.item_id)
                 .where(Movement.role == "RECV", Item.type == ItemType.RAW)).all()
    for mv, it in old:
        fg = s.exec(select(Item).where(Item.material_id == it.material_id, _is(Item.shape_id, it.shape_id),
                                       _is(Item.grade_id, it.grade_id), Item.size_key == it.size_key,
                                       Item.type == ItemType.FG)).first()
        if not fg:
            fg = Item(material_id=it.material_id, shape_id=it.shape_id, grade_id=it.grade_id, size=it.size,
                      size_key=it.size_key, type=ItemType.FG, name="")
            s.add(fg)
            s.flush()
        mv.item_id = fg.id
        s.add(mv)
    refresh_item_names(s)
    s.commit()


def get_party(s: Session, party_id: Optional[int]) -> Party:
    p = s.get(Party, party_id) if party_id else None
    if not p:
        bad("Select a party.")
    return p


def get_vendor(s: Session, vendor_id: Optional[int]) -> Vendor:
    v = s.get(Vendor, vendor_id) if vendor_id else None
    if not v:
        bad("Select a vendor.")
    return v


def stock_map(s: Session, item_ids=None) -> dict:
    stmt = (select(Movement.item_id, func.coalesce(func.sum(Movement.qty), 0.0))
            .join(Entry, Entry.id == Movement.entry_id)
            .where(Entry.deleted_at.is_(None))
            .group_by(Movement.item_id))
    if item_ids:
        stmt = stmt.where(Movement.item_id.in_(list(item_ids)))
    return {iid: q3(q) for iid, q in s.exec(stmt).all()}


def ensure_stock(s: Session, item_ids):
    """Flush pending changes, then make sure no affected item went negative."""
    item_ids = {i for i in item_ids if i}
    if not item_ids:
        return
    s.flush()
    stock = stock_map(s, item_ids)
    for iid in item_ids:
        q = stock.get(iid, 0.0)
        if q < -EPS:
            it = s.get(Item, iid)
            have = q3(q)
            bad(f"Not enough stock of {it.name}. This would make it {fmt(have)} {it.unit}.")


def lot_received(s: Session, lot_ids=None) -> dict:
    """{lot_id: {'RECV': qty, 'SCRAP': qty, 'count': n}} from live Labour In entries."""
    stmt = (select(Entry.lot_id, Movement.role, func.sum(Movement.qty))
            .join(Movement, Movement.entry_id == Entry.id)
            .where(Entry.entry_type == EntryType.LABOUR_IN, Entry.deleted_at.is_(None))
            .group_by(Entry.lot_id, Movement.role))
    cnt = (select(Entry.lot_id, func.count(Entry.id))
           .where(Entry.entry_type == EntryType.LABOUR_IN, Entry.deleted_at.is_(None))
           .group_by(Entry.lot_id))
    if lot_ids is not None:
        stmt = stmt.where(Entry.lot_id.in_(list(lot_ids)))
        cnt = cnt.where(Entry.lot_id.in_(list(lot_ids)))
    out: dict = {}
    for lid, role, q in s.exec(stmt).all():
        out.setdefault(lid, {"RECV": 0.0, "SCRAP": 0.0, "count": 0})[role] = q3(q)
    for lid, n in s.exec(cnt).all():
        out.setdefault(lid, {"RECV": 0.0, "SCRAP": 0.0, "count": 0})["count"] = n
    return out


def lot_views(s: Session, stmt):
    rows = s.execute(stmt.add_columns(Item, Vendor.name, Material.name)
                  .join(Item, Item.id == LabourLot.item_id)
                  .outerjoin(Vendor, Vendor.id == LabourLot.vendor_id)
                  .join(Material, Material.id == Item.material_id)).all()
    if not rows:
        return []
    received = lot_received(s, [row[0].id for row in rows])
    return [format_lot(lot, item, vendor, material, received.get(lot.id, {}))
            for lot, item, vendor, material in rows]


def lot_view(s: Session, lot: LabourLot) -> dict:
    return lot_views(s, select(LabourLot).where(LabourLot.id == lot.id))[0]


def format_lot(lot, item, vendor_name, material_name, rec):
    recv, scrap = rec.get("RECV", 0.0), rec.get("SCRAP", 0.0)
    burn = lot.burn_qty if lot.status == LotStatus.CLOSED else 0.0
    pending = 0.0 if lot.status != LotStatus.OPEN else q3(lot.qty_out - recv - scrap)
    end = lot.closed_date or date.today()
    return {
        "id": lot.id, "challan_no": lot.challan_no, "status": lot.status,
        "vendor_id": lot.vendor_id, "vendor_name": vendor_name if vendor_name is not None else "?",
        "item_id": lot.item_id, "item_name": item.name, "spec": item_spec(item),
        "material_name": material_name, "unit": item.unit,
        "date_out": lot.date_out.isoformat(), "qty_out": q3(lot.qty_out),
        "recv_in": recv, "scrap_in": scrap, "burn": q3(burn), "pending": pending,
        "burn_pct": round(burn / lot.qty_out * 100, 2) if lot.qty_out and burn else 0.0,
        "receipts": rec.get("count", 0), "days_out": (end - lot.date_out).days,
        "is_opening": lot.is_opening, "out_entry_id": lot.out_entry_id,
        "closed_date": lot.closed_date.isoformat() if lot.closed_date else None,
    }


def ensure_lot(s: Session, lot: LabourLot):
    s.flush()
    v = lot_view(s, lot)
    if lot.status == LotStatus.OPEN and v["pending"] < -EPS:
        got = v["recv_in"] + v["scrap_in"]
        bad(f"Challan {lot.challan_no}: received {fmt(got)} kg is more than the "
            f"{fmt(lot.qty_out)} kg sent.")


def entry_views(s: Session, stmt):
    # Fetch related names once and keep each movement query within SQLite's bind limit.
    stmt = (stmt.add_columns(Party.name, Vendor.name, LabourLot, User.name, Item)
            .outerjoin(Party, Party.id == Entry.party_id)
            .outerjoin(Vendor, Vendor.id == Entry.vendor_id)
            .outerjoin(LabourLot, LabourLot.id == Entry.lot_id)
            .outerjoin(User, User.id == Entry.deleted_by)
            .outerjoin(Item, Item.id == LabourLot.item_id))
    for batch in s.execute(stmt).partitions(500):
        lines = {row[0].id: [] for row in batch}
        movements = (select(Movement, Item.name, Item.unit)
                     .join(Item, Item.id == Movement.item_id)
                     .where(Movement.entry_id.in_(list(lines))).order_by(Movement.id))
        for movement, name, unit in s.exec(movements):
            lines[movement.entry_id].append({"item_id": movement.item_id, "item_name": name,
                                             "unit": unit, "qty": q3(movement.qty), "role": movement.role})
        for entry, party, vendor, lot, deleted_by, lot_item in batch:
            yield format_entry(entry, party, vendor, lot, deleted_by, lot_item, lines[entry.id])


def entry_view(s: Session, e: Entry) -> dict:
    return next(entry_views(s, select(Entry).where(Entry.id == e.id)))


def format_entry(e, party_name, vendor_name, lot, deleted_by, lot_item, lines):
    v = {
        "id": e.id, "entry_type": e.entry_type, "date": e.date.isoformat(),
        "party_id": e.party_id, "party_name": party_name,
        "vendor_id": e.vendor_id, "vendor_name": vendor_name,
        "lot_id": e.lot_id, "challan_no": lot.challan_no if lot else None,
        "ref_no": e.ref_no, "hsn": e.hsn, "remarks": e.remarks, "lines": lines,
        "created_at": e.created_at.isoformat(timespec="seconds"),
        "updated_at": e.updated_at.isoformat(timespec="seconds") if e.updated_at else None,
        "deleted_at": e.deleted_at.isoformat(timespec="seconds") if e.deleted_at else None,
        "delete_reason": e.delete_reason,
        "deleted_by": deleted_by,
        "is_opening": False, "closes_lot": False, "burn": 0.0,
    }
    if e.entry_type == EntryType.PURCHASE:
        v["total_qty"] = q3(sum(line["qty"] for line in lines))
    if e.entry_type == EntryType.LABOUR_OUT and lot:
        v["is_opening"] = lot.is_opening
        if lot.is_opening:
            it = lot_item
            v["lines"] = [{"item_id": it.id, "item_name": it.name,
                           "unit": it.unit, "qty": -q3(lot.qty_out), "role": "OUT"}]
        v["lot_status"] = lot.status
    if e.entry_type == EntryType.LABOUR_IN and lot and lot.closed_by_entry_id == e.id \
            and lot.status == LotStatus.CLOSED:
        v["closes_lot"] = True
        v["burn"] = q3(lot.burn_qty)
    return v


def audit(s: Session, action: str, entry_id: Optional[int], detail):
    s.add(AuditLog(action=action, entry_id=entry_id, user_id=CURRENT_USER.get(),
                   detail=json.dumps(detail, default=str, ensure_ascii=False)))


def next_challan(s: Session) -> str:
    n = 0
    for c in s.exec(select(LabourLot.challan_no)).all():
        m = re.fullmatch(r"LO-(\d+)", c or "")
        if m:
            n = max(n, int(m.group(1)))
    return f"LO-{n + 1:04d}"


# ---------------------------------------------------------------- payloads

NAME = PField(max_length=120)
REF = PField("", max_length=60)
REMARKS = PField("", max_length=500)
HSN = PField("", max_length=20)
PASSWORD = PField(max_length=128)


class Spec(BaseModel):
    """What the material is. Stage, type, grade and size are ignored for scrap."""
    stage: Optional[str] = None  # RAW / FG (Finished)
    material_id: Optional[int] = None
    shape_id: Optional[int] = None
    grade_id: Optional[int] = None
    size: str = PField("", max_length=40)


class TradeBody(BaseModel):
    date: Date
    party_id: int
    ref_no: str = REF
    hsn: str = HSN
    remarks: str = REMARKS


class PurchaseLine(BaseModel):
    spec: Spec
    qty: float = PField(gt=0, allow_inf_nan=False)


class PurchaseBody(TradeBody):
    lines: list[PurchaseLine] = PField(min_length=1)

    @model_validator(mode="before")
    @classmethod
    def accept_single_item(cls, data):
        # Existing clients send the first (and only) item on the header.
        if isinstance(data, dict) and "lines" not in data:
            return {**data, "lines": [{"spec": data.get("spec"), "qty": data.get("qty")}]}
        return data


class SaleBody(TradeBody):
    spec: Spec
    qty: float = PField(gt=0)


class OpeningBody(BaseModel):
    date: Date
    spec: Spec
    qty: float = PField(gt=0)
    hsn: str = HSN
    remarks: str = REMARKS


class LabourOutBody(BaseModel):
    date: Date
    vendor_id: int
    spec: Spec
    expected_item_id: Optional[int] = None
    qty: float = PField(gt=0)
    challan_no: str = REF
    hsn: str = HSN
    remarks: str = REMARKS
    is_opening: bool = False


class LabourInBody(BaseModel):
    date: Date
    lot_id: int
    recv: Optional[Spec] = None  # metal that came back; always booked as Finished
    recv_qty: float = PField(default=0, ge=0)
    scrap_material_id: Optional[int] = None
    scrap_qty: float = PField(default=0, ge=0)
    close: bool = False
    ref_no: str = REF
    hsn: str = HSN
    remarks: str = REMARKS


class MaterialBody(BaseModel):
    name: str = NAME
    is_scrap: bool = False
    active: bool = True


class ShapeBody(BaseModel):
    name: str = NAME
    active: bool = True


class GradeBody(BaseModel):
    name: str = NAME
    material_id: int
    active: bool = True


class PartyBody(BaseModel):
    name: str = NAME
    gstin: str = PField("", max_length=20)
    phone: str = PField("", max_length=30)
    active: bool = True


class VendorBody(BaseModel):
    name: str = NAME
    gstin: str = PField("", max_length=20)
    active: bool = True


# ---------------------------------------------------------------- entry writers

def _reset_movements(s: Session, e: Entry) -> set:
    old = s.exec(select(Movement).where(Movement.entry_id == e.id)).all()
    ids = {m.item_id for m in old}
    for m in old:
        s.delete(m)
    s.flush()
    return ids


def write_simple(s: Session, e: Entry, etype: str, b) -> Entry:
    """One movement per item. Check all old and new stock balances together."""
    check_date(b.date)
    e.entry_type, e.date, e.remarks, e.hsn = etype, b.date, b.remarks.strip(), b.hsn.strip()
    if etype in (EntryType.PURCHASE, EntryType.SALE):
        e.party_id = get_party(s, b.party_id).id
        e.ref_no = b.ref_no.strip()
    s.add(e)
    s.flush()
    affected = _reset_movements(s, e)
    sign, role = (-1, "OUT") if etype == EntryType.SALE else (1, "IN")
    lines = b.lines if etype == EntryType.PURCHASE else [b]
    for index, line in enumerate(lines, 1):
        item = resolve_item(s, line.spec)
        qty = q3(line.qty)
        if qty <= 0:
            bad(f"Item {index}: enter at least 0.001 kg.")
        affected.add(item.id)
        s.add(Movement(entry_id=e.id, item_id=item.id, qty=sign * qty, role=role))
    ensure_stock(s, affected)
    return e


def labour_out_item(s: Session, b: LabourOutBody, lot: Optional[LabourLot]) -> Item:
    """A blank size prefers unsized stock, then a single unambiguous size."""
    sp = b.spec
    if b.is_opening or sp.size.strip() or not sp.shape_id:
        return resolve_item(s, sp)
    candidates = s.exec(select(Item).where(
        Item.material_id == sp.material_id, Item.type == sp.stage,
        Item.shape_id == sp.shape_id, _is(Item.grade_id, sp.grade_id))).all()
    if not candidates:
        return resolve_item(s, sp)
    stock = stock_map(s, [i.id for i in candidates])
    # The existing movement will be replaced when editing this challan.
    if lot and not lot.is_opening:
        stock[lot.item_id] = stock.get(lot.item_id, 0) + lot.qty_out
    available = [i for i in candidates if stock.get(i.id, 0) > EPS]
    unsized = next((i for i in available if not i.size_key), None)
    if unsized:
        return unsized
    if len(available) > 1:
        bad("Several sizes are in stock. Select the size being sent.")
    if available:
        return available[0]
    return resolve_item(s, sp)


def write_labour_out(s: Session, e: Entry, b: LabourOutBody, lot: Optional[LabourLot]) -> Entry:
    check_date(b.date)
    vendor = get_vendor(s, b.vendor_id)
    item = labour_out_item(s, b, lot)
    if b.expected_item_id is not None and b.expected_item_id != item.id:
        bad("Available sizes changed. Refresh stock and select the size again.")
    challan = (b.challan_no or "").strip() or next_challan(s)
    dup = s.exec(select(LabourLot).where(func.lower(LabourLot.challan_no) == challan.lower(),
                                         LabourLot.status != LotStatus.CANCELLED)).first()
    if dup and (lot is None or dup.id != lot.id):
        bad(f"Challan no. {challan} is already used.")

    if lot is not None:
        rec = lot_received(s, [lot.id]).get(lot.id, {})
        if rec.get("count"):
            if lot.status == LotStatus.CLOSED:
                bad("This challan is closed. Delete its closing Labour In entry first.")
            if item.id != lot.item_id or b.vendor_id != lot.vendor_id:
                bad("Material/vendor can't change after Labour In entries are made against this challan.")
            if b.is_opening != lot.is_opening:
                bad("Can't change the opening-balance option after Labour In entries are made.")

    e.entry_type, e.date = EntryType.LABOUR_OUT, b.date
    e.vendor_id, e.ref_no, e.remarks, e.hsn = vendor.id, challan, b.remarks.strip(), b.hsn.strip()
    s.add(e)
    s.flush()
    if lot is None:
        lot = LabourLot(challan_no=challan, vendor_id=vendor.id, item_id=item.id,
                        qty_out=q3(b.qty), date_out=b.date, out_entry_id=e.id,
                        is_opening=b.is_opening)
    lot.challan_no, lot.vendor_id, lot.item_id = challan, vendor.id, item.id
    lot.qty_out, lot.date_out, lot.is_opening = q3(b.qty), b.date, b.is_opening
    s.add(lot)
    s.flush()
    e.lot_id = lot.id
    old_ids = _reset_movements(s, e)
    if not b.is_opening:
        s.add(Movement(entry_id=e.id, item_id=item.id, qty=-q3(b.qty), role="OUT"))
    ensure_stock(s, old_ids | {item.id})
    ensure_lot(s, lot)
    return e


def write_labour_in(s: Session, b: LabourInBody) -> Entry:
    check_date(b.date)
    lot = s.get(LabourLot, b.lot_id)
    if not lot or lot.status == LotStatus.CANCELLED:
        bad("Select a challan.")
    if lot.status == LotStatus.CLOSED:
        bad(f"Challan {lot.challan_no} is already closed.")
    if b.date < lot.date_out:
        bad(f"Date is before the challan date ({lot.date_out.strftime('%d-%m-%Y')}).")
    recv_qty, scrap_qty = q3(b.recv_qty), q3(b.scrap_qty)
    if recv_qty <= 0 and scrap_qty <= 0 and not b.close:
        bad("Enter received or scrap quantity.")
    recv_item = None
    if recv_qty > 0:
        recv = Spec(**{**(b.recv.model_dump() if b.recv else {}), "stage": ItemType.FG})
        recv_item = resolve_item(s, recv, "the material received")
    scrap_item = None
    if scrap_qty > 0:
        mat = s.get(Material, b.scrap_material_id) if b.scrap_material_id else None
        if not mat or not mat.is_scrap:
            bad("Select which scrap came back.")
        scrap_item = resolve_item(s, Spec(material_id=mat.id))

    e = Entry(entry_type=EntryType.LABOUR_IN, date=b.date, vendor_id=lot.vendor_id, lot_id=lot.id,
              ref_no=b.ref_no.strip(), hsn=b.hsn.strip(), remarks=b.remarks.strip())
    s.add(e)
    s.flush()
    if recv_item:
        s.add(Movement(entry_id=e.id, item_id=recv_item.id, qty=recv_qty, role="RECV"))
    if scrap_item:
        s.add(Movement(entry_id=e.id, item_id=scrap_item.id, qty=scrap_qty, role="SCRAP"))
    ensure_lot(s, lot)
    pending = lot_view(s, lot)["pending"]
    if b.close or pending <= EPS:
        lot.status = LotStatus.CLOSED
        lot.burn_qty = q3(max(pending, 0.0))
        lot.closed_date = b.date
        lot.closed_by_entry_id = e.id
        s.add(lot)
        s.flush()
    return e


# ---------------------------------------------------------------- routes: entries

def _commit_entry(s: Session, e: Entry, action: str) -> dict:
    s.flush()
    v = entry_view(s, e)
    audit(s, action, e.id, v)
    s.commit()
    return v


@app.post("/api/entries/purchase")
def create_purchase(b: PurchaseBody, s: Session = Depends(get_session)):
    with WRITE_LOCK:
        return _commit_entry(s, write_simple(s, Entry(entry_type=EntryType.PURCHASE, date=b.date),
                                             EntryType.PURCHASE, b), "CREATE")


@app.post("/api/entries/sale")
def create_sale(b: SaleBody, s: Session = Depends(get_session)):
    with WRITE_LOCK:
        return _commit_entry(s, write_simple(s, Entry(entry_type=EntryType.SALE, date=b.date),
                                             EntryType.SALE, b), "CREATE")


@app.post("/api/entries/opening")
def create_opening(b: OpeningBody, s: Session = Depends(get_session)):
    with WRITE_LOCK:
        return _commit_entry(s, write_simple(s, Entry(entry_type=EntryType.OPENING, date=b.date),
                                             EntryType.OPENING, b), "CREATE")


@app.post("/api/entries/labour-out")
def create_labour_out(b: LabourOutBody, s: Session = Depends(get_session)):
    with WRITE_LOCK:
        e = write_labour_out(s, Entry(entry_type=EntryType.LABOUR_OUT, date=b.date), b, None)
        return _commit_entry(s, e, "CREATE")


@app.post("/api/entries/labour-in")
def create_labour_in(b: LabourInBody, s: Session = Depends(get_session)):
    with WRITE_LOCK:
        return _commit_entry(s, write_labour_in(s, b), "CREATE")


def _live_entry(s: Session, entry_id: int) -> Entry:
    e = s.get(Entry, entry_id)
    if not e or e.deleted_at:
        bad("Entry not found.", 404)
    return e


@app.get("/api/entries/{entry_id}")
def get_entry(entry_id: int, s: Session = Depends(get_session)):
    e = s.get(Entry, entry_id)
    if not e:
        bad("Entry not found.", 404)
    v = entry_view(s, e)
    form: dict = {"date": e.date.isoformat(), "remarks": e.remarks, "hsn": e.hsn}
    if e.entry_type in (EntryType.PURCHASE, EntryType.SALE, EntryType.OPENING):
        items = {i.id: i for i in s.exec(select(Item).where(Item.id.in_([l["item_id"] for l in v["lines"]])))}
        lines = [{"spec": item_spec(items[l["item_id"]]), "qty": abs(l["qty"])} for l in v["lines"]]
        if len(lines) > 1:
            form["lines"] = lines
        elif lines:
            form.update(item_id=v["lines"][0]["item_id"], **lines[0])
        if e.entry_type != EntryType.OPENING:
            form.update(party_id=e.party_id, ref_no=e.ref_no)
    elif e.entry_type == EntryType.LABOUR_OUT:
        lot = s.get(LabourLot, e.lot_id)
        form.update(vendor_id=lot.vendor_id, item_id=lot.item_id, spec=item_spec(s.get(Item, lot.item_id)),
                    qty=q3(lot.qty_out), challan_no=lot.challan_no, is_opening=lot.is_opening)
    v["form"] = form
    names = {u.id: u.name for u in s.exec(select(User)).all()}
    v["history"] = [{"at": a.at.isoformat(timespec="seconds"), "action": a.action,
                     "by": names.get(a.user_id)}
                    for a in s.exec(select(AuditLog).where(AuditLog.entry_id == e.id)
                                    .order_by(AuditLog.id)).all()]
    return v


def parse(model, body: dict):
    """Validate like FastAPI does for normal bodies (422 + field messages, not a crash)."""
    try:
        return model(**body)
    except ValidationError as err:
        raise RequestValidationError(err.errors(include_url=False, include_context=False))


@app.put("/api/entries/{entry_id}")
def update_entry(entry_id: int, body: dict = Body(...), s: Session = Depends(get_session)):
    with WRITE_LOCK:
        e = _live_entry(s, entry_id)
        before = entry_view(s, e)
        t = e.entry_type
        if t == EntryType.PURCHASE:
            if len(before["lines"]) > 1 and "lines" not in body:
                bad("Reload the purchase to edit all its items.")
            write_simple(s, e, t, parse(PurchaseBody, body))
        elif t == EntryType.SALE:
            write_simple(s, e, t, parse(SaleBody, body))
        elif t == EntryType.OPENING:
            write_simple(s, e, t, parse(OpeningBody, body))
        elif t == EntryType.LABOUR_OUT:
            write_labour_out(s, e, parse(LabourOutBody, body), s.get(LabourLot, e.lot_id))
        else:
            bad("Labour In entries can't be edited. Delete it and enter again.")
        e.updated_at = now()
        s.add(e)
        s.flush()
        after = entry_view(s, e)
        audit(s, "UPDATE", e.id, {"before": before, "after": after})
        s.commit()
        return after


class DeleteBody(BaseModel):
    reason: str = PField(max_length=200)


@app.delete("/api/entries/{entry_id}")
def delete_entry(entry_id: int, b: DeleteBody, s: Session = Depends(get_session)):
    reason = " ".join(b.reason.split())
    if len(reason) < 3:
        bad("Write why you are deleting this entry.")
    with WRITE_LOCK:
        e = _live_entry(s, entry_id)
        snap = entry_view(s, e)
        item_ids = {m.item_id for m in s.exec(select(Movement).where(Movement.entry_id == e.id)).all()}
        lot = s.get(LabourLot, e.lot_id) if e.lot_id else None

        if e.entry_type == EntryType.LABOUR_OUT and lot:
            if lot_received(s, [lot.id]).get(lot.id, {}).get("count"):
                bad("Labour In entries exist against this challan. Delete those first.")
            lot.status = LotStatus.CANCELLED
            s.add(lot)
        elif e.entry_type == EntryType.LABOUR_IN and lot:
            if lot.status == LotStatus.CLOSED:
                if lot.closed_by_entry_id != e.id:
                    bad(f"Challan {lot.challan_no} is closed. Delete its closing Labour In entry first.")
                lot.status, lot.burn_qty = LotStatus.OPEN, 0.0
                lot.closed_date, lot.closed_by_entry_id = None, None
                s.add(lot)

        e.deleted_at, e.deleted_by, e.delete_reason = now(), CURRENT_USER.get(), reason
        s.add(e)
        ensure_stock(s, item_ids)
        audit(s, "DELETE", e.id, {**snap, "reason": reason})
        s.commit()
        return {"ok": True}


@app.get("/api/entries")
def list_entries(
    entry_type: Optional[str] = None,
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    item_id: Optional[int] = None,
    material_id: Optional[int] = None,
    shape_id: Optional[int] = None,
    grade_id: Optional[int] = None,
    bill_number: Optional[str] = None,
    party_id: Optional[int] = None,
    vendor_id: Optional[int] = None,
    q: Optional[str] = None,
    include_deleted: bool = False,
    limit: int = Query(300, ge=1, le=2000),
    s: Session = Depends(get_session),
):
    stmt = select(Entry)
    if not include_deleted:
        stmt = stmt.where(Entry.deleted_at.is_(None))
    if entry_type:
        stmt = stmt.where(Entry.entry_type == entry_type)
    if date_from:
        stmt = stmt.where(Entry.date >= date_from)
    if date_to:
        stmt = stmt.where(Entry.date <= date_to)
    if party_id:
        stmt = stmt.where(Entry.party_id == party_id)
    if vendor_id:
        stmt = stmt.where(Entry.vendor_id == vendor_id)
    if bill_number and bill_number.strip():
        stmt = stmt.where(Entry.entry_type.in_([EntryType.PURCHASE, EntryType.SALE]),
                          func.lower(Entry.ref_no).contains(bill_number.strip().lower(), autoescape=True))
    if material_id or item_id or shape_id or grade_id:
        items = select(Item.id)
        if material_id:
            items = items.where(Item.material_id == material_id)
        if shape_id:
            items = items.where(Item.shape_id == shape_id)
        if grade_id:
            items = items.where(Item.grade_id == grade_id)
        if item_id:
            items = items.where(Item.id == item_id)
        movements = select(Movement.entry_id).where(Movement.item_id.in_(items))
        # Opening challans have a displayed line but no stock movement.
        openings = select(LabourLot.id).where(LabourLot.is_opening.is_(True), LabourLot.item_id.in_(items))
        stmt = stmt.where(Entry.id.in_(movements) | (
            (Entry.entry_type == EntryType.LABOUR_OUT) & Entry.lot_id.in_(openings)))
    stmt = stmt.order_by(Entry.date.desc(), Entry.id.desc())
    out, needle = [], (q or "").strip().lower()
    if not needle:
        stmt = stmt.limit(limit)
    for v in entry_views(s, stmt):
        if needle:
            hay = " ".join(str(x or "") for x in (
                v["party_name"], v["vendor_name"], v["ref_no"], v["hsn"], v["remarks"], v["challan_no"],
                *[l["item_name"] for l in v["lines"]])).lower()
            if needle not in hay:
                continue
        out.append(v)
        if len(out) >= limit:
            break
    return out


# ---------------------------------------------------------------- routes: lots & stock

@app.get("/api/labour/next-challan")
def api_next_challan(s: Session = Depends(get_session)):
    return {"challan_no": next_challan(s)}


@app.get("/api/lots")
def list_lots(vendor_id: Optional[int] = None, status: Optional[str] = "OPEN",
              s: Session = Depends(get_session)):
    stmt = select(LabourLot).where(LabourLot.status != LotStatus.CANCELLED)
    if vendor_id:
        stmt = stmt.where(LabourLot.vendor_id == vendor_id)
    if status and status != "ALL":
        stmt = stmt.where(LabourLot.status == status)
    return lot_views(s, stmt.order_by(LabourLot.date_out, LabourLot.id))


def item_rows(s: Session) -> list:
    """Every stock line, in master order. `used` = has live entries (so typos with no entries drop out)."""
    stock = stock_map(s)
    rows = [{"id": i.id, "name": i.name, "type": i.type, "unit": i.unit, **item_spec(i), "size_key": i.size_key,
             "stock": stock.get(i.id, 0.0), "used": i.id in stock}
            for i in s.exec(select(Item)).all()]
    return sorted(rows, key=lambda r: (ItemType.ALL.index(r["type"]), r["material_id"], r["shape_id"] or 0,
                                       r["grade_id"] or 0, r["size_key"]))


@app.get("/api/stock")
def get_stock(s: Session = Depends(get_session)):
    items = item_rows(s)
    stmt = select(LabourLot).where(LabourLot.status == LotStatus.OPEN).order_by(LabourLot.date_out)
    return {"items": items, "with_vendors": lot_views(s, stmt)}


@app.get("/api/meta")
def meta(s: Session = Depends(get_session)):
    return {
        "today": date.today().isoformat(),
        "items": item_rows(s),
        "materials": [m.model_dump(mode="json") for m in s.exec(select(Material).order_by(Material.id)).all()],
        "shapes": [m.model_dump(mode="json") for m in s.exec(select(Shape).order_by(Shape.id)).all()],
        "grades": [m.model_dump(mode="json") for m in s.exec(select(Grade).order_by(Grade.id)).all()],
        "parties": [p.model_dump(mode="json") for p in
                    s.exec(select(Party).order_by(func.lower(Party.name))).all()],
        "vendors": [v.model_dump(mode="json") for v in s.exec(select(Vendor).order_by(Vendor.id)).all()],
    }


# ---------------------------------------------------------------- routes: masters

def _clean(name: str, what: str) -> str:
    name = " ".join((name or "").split())
    if not name:
        bad(f"{what} name is required.")
    return name


def _commit_master(s: Session, kind: str, row):
    s.add(row)
    s.flush()
    refresh_item_names(s)
    audit(s, "MASTER", None, {kind: row.model_dump(mode="json")})
    s.commit()
    s.refresh(row)
    return row


@app.post("/api/materials")
def create_material(b: MaterialBody, s: Session = Depends(get_session)):
    return _save_material(s, Material(), b)


@app.put("/api/materials/{material_id}")
def update_material(material_id: int, b: MaterialBody, s: Session = Depends(get_session)):
    m = s.get(Material, material_id) or bad("Material not found.", 404)
    return _save_material(s, m, b)


def _save_material(s: Session, m: Material, b: MaterialBody):
    with WRITE_LOCK:
        name = _clean(b.name, "Material")
        dup = s.exec(select(Material).where(func.lower(Material.name) == name.lower())).first()
        if dup and dup.id != m.id:
            bad(f"Material '{dup.name}' already exists.")
        if m.id and b.is_scrap != m.is_scrap:
            if s.exec(select(Item).where(Item.material_id == m.id)).first():
                bad(f"{m.name} is already used in entries, so it can't switch between scrap and metal.")
            if b.is_scrap and s.exec(select(Grade).where(Grade.material_id == m.id)).first():
                bad(f"{m.name} has grades. Scrap has no grades, so move or hide them first.")
        m.name, m.is_scrap, m.active = name, b.is_scrap, b.active
        return _commit_master(s, "material", m)


@app.post("/api/shapes")
def create_shape(b: ShapeBody, s: Session = Depends(get_session)):
    return _save_shape(s, Shape(), b)


@app.put("/api/shapes/{shape_id}")
def update_shape(shape_id: int, b: ShapeBody, s: Session = Depends(get_session)):
    sh = s.get(Shape, shape_id) or bad("Type not found.", 404)
    return _save_shape(s, sh, b)


def _save_shape(s: Session, sh: Shape, b: ShapeBody):
    with WRITE_LOCK:
        name = _clean(b.name, "Type")
        dup = s.exec(select(Shape).where(func.lower(Shape.name) == name.lower())).first()
        if dup and dup.id != sh.id:
            bad(f"Type '{dup.name}' already exists.")
        sh.name, sh.active = name, b.active
        return _commit_master(s, "shape", sh)


@app.post("/api/grades")
def create_grade(b: GradeBody, s: Session = Depends(get_session)):
    return _save_grade(s, Grade(material_id=b.material_id), b)


@app.put("/api/grades/{grade_id}")
def update_grade(grade_id: int, b: GradeBody, s: Session = Depends(get_session)):
    g = s.get(Grade, grade_id) or bad("Grade not found.", 404)
    return _save_grade(s, g, b)


def _save_grade(s: Session, g: Grade, b: GradeBody):
    with WRITE_LOCK:
        name = _clean(b.name, "Grade")
        mat = s.get(Material, b.material_id)
        if not mat:
            bad("Select the material this grade is for.")
        if mat.is_scrap:
            bad("Scrap has no grades. Pick Brass, Copper or another metal.")
        dup = s.exec(select(Grade).where(Grade.material_id == mat.id, func.lower(Grade.name) == name.lower())).first()
        if dup and dup.id != g.id:
            bad(f"{mat.name} already has grade {dup.name}.")
        if g.id and g.material_id != mat.id and s.exec(select(Item).where(Item.grade_id == g.id)).first():
            bad(f"Grade {g.name} is already used in entries, so it can't move to another material.")
        g.name, g.material_id, g.active = name, mat.id, b.active
        return _commit_master(s, "grade", g)


@app.post("/api/parties")
def create_party(b: PartyBody, s: Session = Depends(get_session)):
    return _save_party(s, Party(), b)


@app.put("/api/parties/{party_id}")
def update_party(party_id: int, b: PartyBody, s: Session = Depends(get_session)):
    p = s.get(Party, party_id) or bad("Party not found.", 404)
    return _save_party(s, p, b)


def _save_party(s: Session, p: Party, b: PartyBody):
    with WRITE_LOCK:
        name = _clean(b.name, "Party")
        dup = s.exec(select(Party).where(func.lower(Party.name) == name.lower())).first()
        if dup and dup.id != p.id:
            bad(f"Party '{dup.name}' already exists. Pick it from the list.")
        p.name, p.gstin, p.phone, p.active = name, b.gstin.strip().upper(), b.phone.strip(), b.active
        s.add(p)
        s.flush()
        audit(s, "MASTER", None, {"party": p.model_dump(mode="json")})
        s.commit()
        s.refresh(p)
        return p


@app.post("/api/vendors")
def create_vendor(b: VendorBody, s: Session = Depends(get_session)):
    return _save_vendor(s, Vendor(), b)


@app.put("/api/vendors/{vendor_id}")
def update_vendor(vendor_id: int, b: VendorBody, s: Session = Depends(get_session)):
    v = s.get(Vendor, vendor_id) or bad("Vendor not found.", 404)
    return _save_vendor(s, v, b)


def _save_vendor(s: Session, v: Vendor, b: VendorBody):
    with WRITE_LOCK:
        name = _clean(b.name, "Vendor")
        dup = s.exec(select(Vendor).where(func.lower(Vendor.name) == name.lower())).first()
        if dup and dup.id != v.id:
            bad(f"Vendor '{dup.name}' already exists.")
        gstin = b.gstin.strip().upper()
        if gstin and not re.fullmatch(r"\d{2}[A-Z0-9]{13}", gstin):
            bad("GSTIN should be 15 characters, starting with the 2-digit state code.")
        v.name, v.gstin, v.active = name, gstin, b.active
        s.add(v)
        s.flush()
        audit(s, "MASTER", None, {"vendor": v.model_dump(mode="json")})
        s.commit()
        s.refresh(v)
        return v


# ---------------------------------------------------------------- routes: login & users

class SetupBody(BaseModel):
    name: str = NAME
    password: str = PASSWORD
    code: str = PField("", max_length=20)


class LoginBody(BaseModel):
    user_id: int
    password: str = PASSWORD


class UserBody(BaseModel):
    name: str = NAME
    active: bool = True
    password: str = PField("", max_length=128)  # blank on edit = keep current password
    # Left out = keep what the user has (new users: not allowed). So a page from before an update,
    # which doesn't know these boxes, can't untick them by saving a user.
    can_write: Optional[bool] = None
    can_delete: Optional[bool] = None
    can_masters: Optional[bool] = None
    is_owner: Optional[bool] = None


def user_view(u: User) -> dict:
    return {"id": u.id, "name": u.name, "active": u.active, **{p: getattr(u, p) for p in Perm.ALL}}


def grant_all(u: User):
    for p in Perm.ALL:
        setattr(u, p, True)


def check_password(pw: str):
    if len(pw) < MIN_PASSWORD:
        bad(f"Password must be at least {MIN_PASSWORD} characters.")


def is_https(request: Request) -> bool:
    """HTTPS directly, via a forwarding proxy, or a Tailscale https://<pc>.<tailnet>.ts.net address."""
    return request.url.scheme == "https" or request.headers.get("host", "").split(":")[0].endswith(".ts.net")


def start_session(s: Session, u: User, request: Request, response: Response) -> dict:
    token = secrets.token_urlsafe(32)
    s.execute(delete(LoginSession).where(  # tidy expired logins
        LoginSession.created_at < datetime.now() - timedelta(days=SESSION_DAYS)))
    s.add(LoginSession(token_hash=token_hash(token), user_id=u.id))
    s.commit()
    response.set_cookie(COOKIE, token, max_age=SESSION_DAYS * 86400, httponly=True, samesite="lax",
                        secure=is_https(request))
    return user_view(u)


@app.get("/healthz")
def health():
    # Startup checks database connectivity. Keep idle probes from waking Neon.
    return {"status": "ok"}


@app.get("/api/auth/state")
def auth_state(request: Request, s: Session = Depends(get_session)):
    """Everything the login screen needs. Names only, no roles."""
    users = s.exec(select(User).order_by(func.lower(User.name))).all()
    me = user_for_token(s, request.cookies.get(COOKIE))
    return {"setup_needed": not users,
            "users": [{"id": u.id, "name": u.name} for u in users if u.active],
            "me": user_view(me) if me else None}


@app.post("/api/auth/setup")
def auth_setup(b: SetupBody, request: Request, response: Response, s: Session = Depends(get_session)):
    """First run only: create the first editor. Needs the code printed in the server window."""
    with WRITE_LOCK:
        if s.exec(select(User)).first():
            bad("Already set up. Log in instead.", 409)
        check_lock("setup")
        if not SETUP_CODE or not hmac.compare_digest(b.code.strip().upper(), SETUP_CODE):
            record_fail("setup")
            bad("Wrong setup code. It is shown in the window where the app was started.")
        check_password(b.password)
        u = User(name=_clean(b.name, "Your"), pw_hash=hash_pw(b.password))
        grant_all(u)  # the first person is the owner, with every permission
        s.add(u)
        s.flush()
        out = start_session(s, u, request, response)
        ensure_setup_code()  # clears it
        return out


@app.post("/api/auth/login")
def auth_login(b: LoginBody, request: Request, response: Response, s: Session = Depends(get_session)):
    u = s.get(User, b.user_id)
    if not u or not u.active:
        bad("Select your name.")
    check_lock(u.id)
    if not check_pw(b.password, u.pw_hash):
        record_fail(u.id)
        bad("Wrong password.")
    FAILS.pop(u.id, None)
    return start_session(s, u, request, response)


@app.post("/api/auth/logout")
def auth_logout(request: Request, response: Response, s: Session = Depends(get_session)):
    token = request.cookies.get(COOKIE)
    row = s.get(LoginSession, token_hash(token)) if token else None
    if row:
        s.delete(row)
        s.commit()
    response.delete_cookie(COOKIE)
    return {"ok": True}


@app.get("/api/users")
def list_users(s: Session = Depends(get_session)):
    return [user_view(u) for u in s.exec(select(User).order_by(func.lower(User.name))).all()]


@app.post("/api/users")
def create_user(b: UserBody, request: Request, s: Session = Depends(get_session)):
    check_password(b.password)
    return _save_user(s, User(pw_hash=""), b, request)


@app.put("/api/users/{user_id}")
def update_user(user_id: int, b: UserBody, request: Request, s: Session = Depends(get_session)):
    u = s.get(User, user_id) or bad("User not found.", 404)
    if b.password:
        check_password(b.password)
    return _save_user(s, u, b, request)


def _save_user(s: Session, u: User, b: UserBody, request: Request):
    with WRITE_LOCK:
        name = _clean(b.name, "User")
        dup = s.exec(select(User).where(func.lower(User.name) == name.lower())).first()
        if dup and dup.id != u.id:
            bad(f"User '{dup.name}' already exists.")
        u.name, u.active = name, b.active
        for p in Perm.ALL:
            if getattr(b, p) is not None:
                setattr(u, p, getattr(b, p))
        if b.password:
            u.pw_hash = hash_pw(b.password)
        s.add(u)
        s.flush()
        if not s.exec(select(User).where(User.is_owner, User.active)).first():
            bad("Keep at least one active owner, or nobody can manage users.")
        if u.id and (b.password or not u.active):  # log them out everywhere except this browser
            mine = token_hash(request.cookies.get(COOKIE) or "")
            s.execute(delete(LoginSession).where(
                LoginSession.user_id == u.id, LoginSession.token_hash != mine))
        audit(s, "MASTER", None, {"user": user_view(u)})
        s.commit()
        s.refresh(u)
        return user_view(u)


# ---------------------------------------------------------------- routes: reports
# Each report returns {"tables": [{key, title, cols, rows, total?}]}. cols are
# [field, label, kind]; kind is "num" (qty), "pct", "date", "days" or "" (text).
# The browser draws every table the same way and exports any of them as CSV.

AGING_BUCKETS = ((90, "0–90 days"), (180, "91–180 days"), (365, "181–365 days"), (10**9, "Over 1 year"))


def check_period(date_from: date, date_to: date):
    if date_from > date_to:
        bad("From date is after To date.")


def _sum_rows(rows, fields) -> dict:
    return {f: q3(sum(r[f] for r in rows)) for f in fields}


def _pct(part: float, whole: float) -> float:
    return round(part / whole * 100, 2) if whole else 0.0


@app.get("/api/reports/reconciliation")
def report_reconciliation(date_from: date, date_to: date, s: Session = Depends(get_session)):
    """Per stock line: opening + in − out = closing, over the period."""
    check_period(date_from, date_to)
    moves = (select(Movement.item_id, Entry.entry_type, func.sum(Movement.qty))
             .join(Entry, Entry.id == Movement.entry_id).where(Entry.deleted_at.is_(None))
             .group_by(Movement.item_id, Entry.entry_type))
    before: dict = {}
    for iid, _, q in s.exec(moves.where(Entry.date < date_from)).all():
        before[iid] = before.get(iid, 0.0) + q
    during: dict = {}
    for iid, et, q in s.exec(moves.where(Entry.date >= date_from, Entry.date <= date_to)).all():
        during.setdefault(iid, {})[et] = q
    fields = ("opening", "purchase", "opening_entry", "job_in", "job_out", "sale", "closing")
    rows = []
    mats, shapes, grades = ({r.id: r.name for r in s.exec(select(t)).all()} for t in (Material, Shape, Grade))
    for it in item_rows(s):
        d = during.get(it["id"], {})
        r = {"item": it["name"], "stage": STAGE_NAMES.get(it["type"], "Scrap"),
             "material": mats[it["material_id"]], "shape": shapes.get(it["shape_id"], ""),
             "grade": grades.get(it["grade_id"], ""), "size": it["size"], "unit": it["unit"],
             "opening": q3(before.get(it["id"], 0.0)),
             "purchase": q3(d.get(EntryType.PURCHASE, 0.0)),
             "opening_entry": q3(d.get(EntryType.OPENING, 0.0)),
             "job_in": q3(d.get(EntryType.LABOUR_IN, 0.0)),
             "job_out": q3(-d.get(EntryType.LABOUR_OUT, 0.0)),
             "sale": q3(-d.get(EntryType.SALE, 0.0))}
        r["closing"] = q3(r["opening"] + r["purchase"] + r["opening_entry"] + r["job_in"]
                          - r["job_out"] - r["sale"])
        if any(abs(r[f]) > EPS for f in fields):
            rows.append(r)
    cols = [["stage", "Stage", ""], ["material", "Material", ""], ["shape", "Type", ""], ["grade", "Grade", ""], ["size", "Size", ""],
            ["unit", "Unit", ""],
            ["opening", "Opening", "num"], ["purchase", "Purchased", "num"],
            ["opening_entry", "Opening entry", "num"], ["job_out", "Job work out", "num"],
            ["job_in", "Job work in", "num"], ["sale", "Sold", "num"], ["closing", "Closing", "num"]]
    return {"tables": [{"key": "reconciliation", "title": "Stock reconciliation", "cols": cols, "rows": rows}]}


@app.get("/api/reports/vendor-pending")
def report_vendor_pending(s: Session = Depends(get_session)):
    """Material with vendors right now, by how long it has been out."""
    stmt = (select(LabourLot).where(LabourLot.status == LotStatus.OPEN)
                  .order_by(LabourLot.date_out, LabourLot.id))
    rows = []
    for v in lot_views(s, stmt):
        rows.append({"vendor": v["vendor_name"], "challan_no": v["challan_no"], "date_out": v["date_out"],
                     "item": v["item_name"], "sent": v["qty_out"], "received": q3(v["recv_in"] + v["scrap_in"]),
                     "pending": v["pending"], "days_out": v["days_out"],
                     "bucket": next(b for lim, b in AGING_BUCKETS if v["days_out"] <= lim)})
    names = [b for _, b in AGING_BUCKETS]
    summary = []
    for vendor in sorted({r["vendor"] for r in rows}, key=str.lower):
        mine = [r for r in rows if r["vendor"] == vendor]
        row = {"vendor": vendor, "challans": len(mine), "pending": q3(sum(r["pending"] for r in mine))}
        row.update({b: q3(sum(r["pending"] for r in mine if r["bucket"] == b)) for b in names})
        summary.append(row)
    total = {"vendor": "Total", "challans": len(rows), **_sum_rows(summary, ["pending", *names])}
    return {"tables": [
        {"key": "vendor-summary", "title": "Pending by vendor (kg)",
         "cols": [["vendor", "Vendor", ""], ["challans", "Challans", ""],
                  *[[b, b, "num"] for b in names], ["pending", "Total pending", "num"]],
         "rows": summary, "total": total},
        {"key": "vendor-challans", "title": "Open challans",
         "cols": [["vendor", "Vendor", ""], ["challan_no", "Challan", ""], ["date_out", "Sent on", "date"],
                  ["item", "Material", ""], ["sent", "Sent", "num"], ["received", "Received", "num"],
                  ["pending", "Pending", "num"], ["days_out", "Days out", "days"]],
         "rows": rows},
    ]}


@app.get("/api/reports/burn")
def report_burn(date_from: date, date_to: date, s: Session = Depends(get_session)):
    """Loss on challans closed in the period."""
    check_period(date_from, date_to)
    stmt = (select(LabourLot).where(LabourLot.status == LotStatus.CLOSED,
                                          LabourLot.closed_date >= date_from,
                                          LabourLot.closed_date <= date_to)
                  .order_by(LabourLot.closed_date, LabourLot.id))
    rows = []
    for v in lot_views(s, stmt):
        rows.append({"vendor": v["vendor_name"], "challan_no": v["challan_no"], "material": v["material_name"],
                     "item": v["item_name"], "date_out": v["date_out"], "closed": v["closed_date"],
                     "sent": v["qty_out"], "received": v["recv_in"], "scrap": v["scrap_in"],
                     "burn": v["burn"], "burn_pct": v["burn_pct"]})
    qty = ["sent", "received", "scrap", "burn"]

    def group(field, label):
        out = []
        for key in sorted({r[field] for r in rows}, key=str.lower):
            g = _sum_rows([r for r in rows if r[field] == key], qty)
            out.append({field: key, "challans": sum(1 for r in rows if r[field] == key), **g,
                        "burn_pct": _pct(g["burn"], g["sent"])})
        tot = _sum_rows(rows, qty)
        return {"key": f"burn-by-{field}", "title": f"Burn by {label}",
                "cols": [[field, label.capitalize(), ""], ["challans", "Challans", ""],
                         *[[f, n, "num"] for f, n in zip(qty, ("Sent", "Received", "Scrap", "Burn"))],
                         ["burn_pct", "Burn %", "pct"]],
                "rows": out, "total": {field: "Total", "challans": len(rows), **tot,
                                       "burn_pct": _pct(tot["burn"], tot["sent"])}}

    return {"tables": [
        group("vendor", "vendor"), group("material", "material"),
        {"key": "burn-challans", "title": "Closed challans",
         "cols": [["vendor", "Vendor", ""], ["challan_no", "Challan", ""], ["item", "Material", ""],
                  ["date_out", "Sent on", "date"], ["closed", "Closed on", "date"], ["sent", "Sent", "num"],
                  ["received", "Received", "num"], ["scrap", "Scrap", "num"], ["burn", "Burn", "num"],
                  ["burn_pct", "Burn %", "pct"]],
         "rows": rows},
    ]}


# ---------------------------------------------------------------- backup

def make_backup(path: Path) -> Path:
    if engine.dialect.name == "postgresql":
        # Keep downloads compatible with the desktop app, even during concurrent edits.
        snapshot = create_engine(f"sqlite:///{path}")
        try:
            with engine.connect() as source, snapshot.begin() as dest:
                source.execution_options(isolation_level="REPEATABLE READ")
                SQLModel.metadata.create_all(dest)
                for table in SQLModel.metadata.tables.values():
                    rows = source.execute(table.select()).mappings()
                    for batch in rows.partitions(500):
                        dest.execute(table.insert(), [dict(row) for row in batch])
        except Exception:
            path.unlink(missing_ok=True)
            raise
        finally:
            snapshot.dispose()
        return path

    return backup_sqlite(path)


def backup_sqlite(path: Path) -> Path:
    src = sqlite3.connect(DB_PATH)
    dst = sqlite3.connect(path)
    with dst:
        src.backup(dst)
    dst.close()
    src.close()
    return path


OFFSITE_ERROR = {"msg": ""}  # last off-site copy problem, shown to the owner in Masters → Backup


def copy_offsite(src: Path, keep: int = 30):
    """Copy a backup into OFFSITE_DIR, a folder that Google Drive / OneDrive uploads. The folder's
    parent must already exist, so a missing Drive install shows as an error instead of a
    local folder that never uploads."""
    if not OFFSITE_DIR:
        OFFSITE_ERROR["msg"] = ""
        return
    try:
        d = Path(OFFSITE_DIR)
        d.mkdir(exist_ok=True)
        dst = d / src.name
        if not dst.exists():
            tmp = dst.with_name(dst.name + ".part")  # sync apps never see a half-written file
            shutil.copyfile(src, tmp)
            tmp.replace(dst)
        for old in sorted(d.glob("auto-*.db"))[:-keep]:
            old.unlink(missing_ok=True)
        OFFSITE_ERROR["msg"] = ""
    except OSError as err:
        OFFSITE_ERROR["msg"] = str(err)
        log.error(f"Off-site backup to {OFFSITE_DIR} failed: {err}")


def daily_auto_backup(keep: int = 30):
    if engine.dialect.name == "sqlite" and not DB_PATH.exists():
        return
    target = BACKUP_DIR / f"auto-{date.today().isoformat()}.db"
    if not target.exists():
        make_backup(target)
    autos = sorted(BACKUP_DIR.glob("auto-*.db"))
    for old in autos[:-keep]:
        old.unlink(missing_ok=True)
    copy_offsite(target, keep)  # every hour, so it catches up after Drive was unavailable


def _backup_loop():
    """The app may run for weeks without a restart, so check for today's copy every hour."""
    while True:
        time.sleep(3600)
        try:
            daily_auto_backup()
        except Exception as err:  # keep the loop alive; the next hour tries again
            log.error(f"Automatic backup failed: {err}")


@app.get("/api/backup/status")
def backup_status():
    """For the owner: are the daily copies happening, here and off-site?"""
    day = lambda paths: paths[-1].stem.removeprefix("auto-") if paths else None  # noqa: E731
    off = Path(OFFSITE_DIR) if OFFSITE_DIR else None
    return {"postgres": engine.dialect.name == "postgresql",
            "last_local": day(sorted(BACKUP_DIR.glob("auto-*.db"))),
            "offsite_dir": OFFSITE_DIR,
            "last_offsite": day(sorted(off.glob("auto-*.db"))) if off and off.is_dir() else None,
            "offsite_error": OFFSITE_ERROR["msg"]}


@app.get("/api/backup")
def download_backup():
    path = make_backup(BACKUP_DIR / f"download-{secrets.token_hex(4)}.db")
    return FileResponse(path, filename=f"stock-{datetime.now():%Y%m%d-%H%M%S}.db",
                        media_type="application/octet-stream",
                        background=BackgroundTask(path.unlink, missing_ok=True))  # temp copy, delete once sent


# ---------------------------------------------------------------- startup + static

def reset_flat_item_tables():
    """Before materials/types/grades, items were one flat list and the data was trial data only.
    Such a database gets a backup copy, then its stock tables are dropped (users, parties and
    vendors stay) so they are made again in the new shape."""
    if not DB_PATH.exists():
        return
    con = sqlite3.connect(DB_PATH)
    cols = {r[1] for r in con.execute("PRAGMA table_info(item)")}
    con.close()
    if not cols or "material_id" in cols:
        return
    copy = backup_sqlite(BACKUP_DIR / f"before-material-grades-{datetime.now():%Y%m%d-%H%M%S}.db")
    con = sqlite3.connect(DB_PATH)
    with con:
        for t in ("movement", "labourlot", "entry", "item", "auditlog"):
            con.execute(f"DROP TABLE IF EXISTS {t}")
    con.close()
    log.warning(f"Stock entries were reset for the new Material / Type / Grade / Size fields. "
                f"The old data is saved in {copy}")


def add_missing_columns(conn):
    """create_all doesn't add columns to existing tables, so new columns are added here."""
    added = set()
    for table, col, ddl in (("auditlog", "user_id", "INTEGER"),
                            ("vendor", "gstin", "VARCHAR NOT NULL DEFAULT ''"),
                            ("entry", "deleted_by", "INTEGER"),
                            ("entry", "delete_reason", "VARCHAR NOT NULL DEFAULT ''"),
                            *(("user", p, "BOOLEAN NOT NULL DEFAULT 0") for p in Perm.ALL)):
        if col not in {r[1] for r in conn.exec_driver_sql(f"PRAGMA table_info({table})")}:
            conn.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
            added.add(col)
    if Perm.OWNER in added:  # upgrading from Editor/Viewer: editors keep doing everything
        conn.exec_driver_sql(f"UPDATE user SET {', '.join(f'{p} = 1' for p in Perm.ALL)} "
                             f"WHERE role = '{Role.EDITOR}'")


def init_db():
    if engine.dialect.name == "sqlite":
        reset_flat_item_tables()
    SQLModel.metadata.create_all(engine)
    if engine.dialect.name == "sqlite":
        with engine.begin() as conn:
            add_missing_columns(conn)
    with Session(engine) as s:
        seed(s)
        move_received_to_finished(s)
    if engine.dialect.name == "sqlite" or OFFSITE_DIR:
        daily_auto_backup()


init_db()  # runs on import, so tables exist before the first request
if engine.dialect.name == "postgresql":
    log.info("PostgreSQL ledger ready")
ensure_setup_code()
if engine.dialect.name == "sqlite" or OFFSITE_DIR:
    threading.Thread(target=_backup_loop, daemon=True).start()
app.mount("/", StaticFiles(directory=BASE / "static", html=True), name="static")


def reset_password(name: str, password: str) -> str:
    """Locked-out recovery, run on the PC itself: makes `name` an active owner (all permissions) with a new password."""
    if len(password) < MIN_PASSWORD:
        return f"Password must be at least {MIN_PASSWORD} characters."
    with Session(engine) as s:
        u = s.exec(select(User).where(func.lower(User.name) == name.strip().lower())).first()
        if not u:
            return f"No user called '{name}'. Users: " + ", ".join(x.name for x in s.exec(select(User)).all())
        u.pw_hash, u.active = hash_pw(password), True
        grant_all(u)
        s.add(u)
        s.execute(delete(LoginSession).where(LoginSession.user_id == u.id))
        s.commit()
        return f"Done. {u.name} is an active owner with every permission and the new password."


if __name__ == "__main__":
    import sys
    if sys.argv[1:2] == ["reset-password"] and len(sys.argv) == 4:
        sys.exit(print(reset_password(sys.argv[2], sys.argv[3])))
    import uvicorn
    # One process only: WRITE_LOCK and the login lockout live in this process's memory.
    log_config = {  # server errors to data/logs/server.log as well as the window
        "version": 1, "disable_existing_loggers": False,
        "formatters": {"plain": {"format": "%(asctime)s %(levelname)s %(message)s"}},
        "handlers": {
            "console": {"class": "logging.StreamHandler", "formatter": "plain"},
            "file": {"class": "logging.handlers.RotatingFileHandler", "filename": str(LOG_DIR / "server.log"),
                     "maxBytes": 1_000_000, "backupCount": 5, "encoding": "utf-8", "formatter": "plain"}},
        "loggers": {"uvicorn": {"handlers": ["console", "file"], "level": "INFO", "propagate": False},
                    "uvicorn.access": {"handlers": ["console"], "level": "INFO", "propagate": False}},
    }
    # Tailscale (tailscale serve) and anything else on this PC that forwards requests talks to us
    # from 127.0.0.1; uvicorn trusts its X-Forwarded-* headers by default, so cookies know about HTTPS.
    uvicorn.run(app, host=setting("server", "host", "HOST", "0.0.0.0"),
                port=int(setting("server", "port", "PORT", "8000")), log_config=log_config)
