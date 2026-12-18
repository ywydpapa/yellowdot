import hmac
import io
import os
import re
import uuid
import hashlib
from typing import Optional
from contextlib import asynccontextmanager
import dotenv
from PIL import Image
from pydantic import BaseModel
from fastapi import FastAPI, Request, Form, Depends, HTTPException, File, UploadFile, Header
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware
from sqlalchemy import text

from database import get_db, IS_SQLITE
from init_db import init_database

dotenv.load_dotenv()
SECRET_KEY = os.getenv("SECRET_KEY", "yellowdot-dev-secret-key-2026")
USER_CREATE_API_KEY = os.getenv("USER_CREATE_API_KEY", "").strip()

ORG_TYPE_LABELS = {
    "REGION": "지역 / 주소",
    "SCHOOL": "학교 / 동문",
    "ORG": "직장 / 기타조직",
    "GENERAL": "일반 / 자유"
}

GROUP_TYPE_LABELS = {
    "GENERAL": "일반 모임",
    "ALUMNI": "동문회 / 동창회",
    "REGION": "지역 / 향우회",
    "GOLF": "골프 / 스포츠",
    "HOBBY": "취미 / 동호회",
    "BUSINESS": "비즈니스 / 포럼"
}


def hash_pw(pw: str) -> str:
    return hashlib.sha256(pw.encode("utf-8")).hexdigest()


async def save_member_image(upload: Optional[UploadFile], prefix: str, member_no: int) -> Optional[str]:
    """업로드된 이미지(사진/명함)를 검증 후 저장하고 정적 URL 경로를 반환."""
    if not upload or not upload.filename:
        return None
    ext = os.path.splitext(upload.filename)[1].lower()
    if ext not in ALLOWED_IMAGE_EXTS:
        raise HTTPException(status_code=400, detail="지원하지 않는 이미지 형식입니다. (jpg, png, gif, webp)")
    data = await upload.read()
    if not data:
        return None
    if len(data) > MAX_IMAGE_BYTES:
        raise HTTPException(status_code=400, detail="이미지 크기는 10MB 이하만 업로드할 수 있습니다.")
    try:
        with Image.open(io.BytesIO(data)) as img:
            img.verify()
    except Exception:
        raise HTTPException(status_code=400, detail="유효한 이미지 파일이 아닙니다.")

    os.makedirs(MEMBER_UPLOAD_DIR, exist_ok=True)
    fname = f"{prefix}_{member_no}_{uuid.uuid4().hex[:8]}{ext}"
    fpath = os.path.join(MEMBER_UPLOAD_DIR, fname)
    with open(fpath, "wb") as f:
        f.write(data)
    return f"/static/uploads/members/{fname}"


def delete_member_image(rel_path: Optional[str]):
    """기존에 저장된 회원 이미지 파일 삭제."""
    if not rel_path or not rel_path.startswith("/static/uploads/members/"):
        return
    fname = os.path.basename(rel_path)
    fpath = os.path.join(MEMBER_UPLOAD_DIR, fname)
    if os.path.isfile(fpath):
        try:
            os.remove(fpath)
        except OSError:
            pass


async def resolve_member_images(
    db,
    member_no: int,
    photo_file: Optional[UploadFile],
    card_file: Optional[UploadFile],
    remove_photo: str = "",
    remove_card: str = ""
):
    """기존 사진/명함 경로를 조회하고 업로드·삭제 요청에 따라 새 경로를 반환."""
    res = await db.execute(text("SELECT photoPath, cardPath FROM ydMember WHERE memberNo = :memberNo"), {"memberNo": member_no})
    row = res.fetchone()
    old_photo = row._mapping["photoPath"] if row else None
    old_card = row._mapping["cardPath"] if row else None

    new_photo = old_photo
    if remove_photo == "1" and old_photo:
        delete_member_image(old_photo)
        new_photo = None
    uploaded_photo = await save_member_image(photo_file, "photo", member_no)
    if uploaded_photo:
        if old_photo and old_photo != uploaded_photo:
            delete_member_image(old_photo)
        new_photo = uploaded_photo

    new_card = old_card
    if remove_card == "1" and old_card:
        delete_member_image(old_card)
        new_card = None
    uploaded_card = await save_member_image(card_file, "card", member_no)
    if uploaded_card:
        if old_card and old_card != uploaded_card:
            delete_member_image(old_card)
        new_card = uploaded_card

    return new_photo, new_card


async def save_group_doc_file(upload: Optional[UploadFile], group_no: int):
    """모임 회칙/문서 첨부파일 검증 후 저장하고 (정적 URL 경로, 원본 파일명) 반환."""
    if not upload or not upload.filename:
        return None, None
    orig_name = os.path.basename(upload.filename)
    ext = os.path.splitext(orig_name)[1].lower()
    if ext not in ALLOWED_DOC_EXTS:
        raise HTTPException(status_code=400, detail="지원하지 않는 문서 파일 형식입니다.")
    data = await upload.read()
    if not data:
        return None, None
    if len(data) > MAX_DOC_BYTES:
        raise HTTPException(status_code=400, detail="첨부파일 크기는 20MB 이하만 업로드할 수 있습니다.")

    os.makedirs(DOC_UPLOAD_DIR, exist_ok=True)
    fname = f"doc_{group_no}_{uuid.uuid4().hex[:8]}{ext}"
    fpath = os.path.join(DOC_UPLOAD_DIR, fname)
    with open(fpath, "wb") as f:
        f.write(data)
    return f"/static/uploads/docs/{fname}", orig_name


def delete_group_doc_file(rel_path: Optional[str]):
    """기존에 저장된 문서 첨부파일 삭제."""
    if not rel_path or not rel_path.startswith("/static/uploads/docs/"):
        return
    fname = os.path.basename(rel_path)
    fpath = os.path.join(DOC_UPLOAD_DIR, fname)
    if os.path.isfile(fpath):
        try:
            os.remove(fpath)
        except OSError:
            pass


def sanitize_doc_html(html_text: str) -> str:
    """문서 HTML 본문에서 script/iframe 및 inline event handler 제거."""
    cleaned = re.sub(r"(?is)<\s*(script|iframe|object|embed)[^>]*>.*?<\s*/\s*\1\s*>", "", html_text)
    cleaned = re.sub(r"(?is)\s+on\w+\s*=\s*(\"[^\"]*\"|'[^']*'|[^\s>]+)", "", cleaned)
    return cleaned


def require_admin(request: Request):
    """관리자 세션 확인. 미로그인이면 None, 일반 회원이면 403 예외 발생."""
    user_no = request.session.get("user_No")
    if not user_no:
        return None
    if request.session.get("user_Role") != "ADMIN":
        raise HTTPException(status_code=403, detail="관리자 권한이 필요합니다.")
    return user_no


async def create_member_record(
    db,
    login_id: str,
    password: str,
    member_name: str,
    phone: str = "",
    email: str = "",
    member_mf: str = "M",
    birth_date: str = "",
    birth_type: str = "S",
    address: str = "",
    company_name: str = "",
    job_title: str = "",
    role: str = "USER",
) -> Optional[int]:
    """중복 아이디 확인 후 ydMember에 회원을 생성하고 memberNo 반환. 중복 시 None 반환."""
    clean_id = login_id.strip()
    chk = await db.execute(text("SELECT memberNo FROM ydMember WHERE loginId = :loginId"), {"loginId": clean_id})
    if chk.fetchone():
        return None

    res = await db.execute(text("""
        INSERT INTO ydMember (
            loginId, password, memberName, phone, email, memberMF,
            birthDate, birthType, address, companyName, jobTitle, role
        ) VALUES (
            :loginId, :password, :memberName, :phone, :email, :memberMF,
            :birthDate, :birthType, :address, :companyName, :jobTitle, :role
        )
    """), {
        "loginId": clean_id,
        "password": hash_pw(password),
        "memberName": member_name.strip(),
        "phone": phone.strip(),
        "email": email.strip(),
        "memberMF": member_mf,
        "birthDate": birth_date.strip(),
        "birthType": birth_type,
        "address": address.strip(),
        "companyName": company_name.strip(),
        "jobTitle": job_title.strip(),
        "role": role if role in ("USER", "ADMIN") else "USER"
    })
    new_member_no = res.lastrowid if hasattr(res, "lastrowid") and res.lastrowid else None
    if not new_member_no:
        id_res = await db.execute(text("SELECT MAX(memberNo) FROM ydMember"))
        new_member_no = id_res.scalar_one()
    return new_member_no


def can_manage_group(request: Request, group_role: Optional[str]) -> bool:
    """시스템 관리자 또는 모임 관리자/운영진(ADMIN, STAFF) 여부 반환."""
    if request.session.get("user_Role") == "ADMIN":
        return True
    return group_role in ("ADMIN", "STAFF")


async def get_member_group_role(db, group_no: int, member_no: int) -> Optional[str]:
    """해당 모임에서의 회원 권한(groupRole) 조회."""
    res = await db.execute(text("""
        SELECT groupRole FROM ydGroupMember
        WHERE groupNo = :groupNo AND memberNo = :memberNo AND COALESCE(attrib, '') NOT LIKE '%XXX%'
    """), {"groupNo": group_no, "memberNo": member_no})
    row = res.fetchone()
    return row._mapping["groupRole"] if row else None


async def create_board_record(
    db,
    group_no: int,
    board_type: str,
    title: str,
    content: str = "",
    event_date: str = "",
    event_location: str = "",
    author_no: Optional[int] = None,
) -> int:
    """ydBoard에 공지/일정을 등록하고 boardNo를 반환."""
    res = await db.execute(text("""
        INSERT INTO ydBoard (groupNo, boardType, title, content, eventDate, eventLocation, authorNo)
        VALUES (:groupNo, :boardType, :title, :content, :eventDate, :eventLocation, :authorNo)
    """), {
        "groupNo": group_no,
        "boardType": board_type,
        "title": title.strip(),
        "content": content.strip(),
        "eventDate": event_date.strip(),
        "eventLocation": event_location.strip(),
        "authorNo": author_no
    })
    new_board_no = res.lastrowid if hasattr(res, "lastrowid") and res.lastrowid else None
    if not new_board_no:
        id_res = await db.execute(text("SELECT MAX(boardNo) FROM ydBoard"))
        new_board_no = id_res.scalar_one()
    return new_board_no


def verify_api_key(x_api_key: Optional[str], body_key: Optional[str]) -> Optional[JSONResponse]:
    """앱 연동 API용 암호 검증. 실패 시 에러 JSONResponse 반환, 성공 시 None 반환."""
    if not USER_CREATE_API_KEY:
        return JSONResponse(
            {"status": "error", "message": "서버에 API 암호(USER_CREATE_API_KEY)가 설정되지 않았습니다."},
            status_code=503
        )
    provided_key = (x_api_key or body_key or "").strip()
    if not provided_key or not hmac.compare_digest(provided_key, USER_CREATE_API_KEY):
        return JSONResponse(
            {"status": "error", "message": "API 암호가 올바르지 않습니다."},
            status_code=401
        )
    return None


async def record_member_history(
    db,
    member_no: int,
    new_company: str,
    new_job: str,
    new_address: str,
    changed_by: int
):
    """직장(companyName/jobTitle) 또는 주소(address) 변경 시 ydMemberHistory에 이력 기록."""
    prev_res = await db.execute(text("""
        SELECT companyName, jobTitle, address
        FROM ydMember
        WHERE memberNo = :memberNo
    """), {"memberNo": member_no})
    prev_row = prev_res.fetchone()
    if not prev_row:
        return

    prev_map = prev_row._mapping
    old_company = (prev_map["companyName"] or "").strip()
    old_job = (prev_map["jobTitle"] or "").strip()
    old_address = (prev_map["address"] or "").strip()

    if old_company != new_company or old_job != new_job:
        await db.execute(text("""
            INSERT INTO ydMemberHistory (
                memberNo, changeType, prevCompanyName, newCompanyName,
                prevJobTitle, newJobTitle, changedBy
            ) VALUES (
                :memberNo, 'WORK', :prevCompanyName, :newCompanyName,
                :prevJobTitle, :newJobTitle, :changedBy
            )
        """), {
            "memberNo": member_no,
            "prevCompanyName": old_company or None,
            "newCompanyName": new_company or None,
            "prevJobTitle": old_job or None,
            "newJobTitle": new_job or None,
            "changedBy": changed_by
        })

    if old_address != new_address:
        await db.execute(text("""
            INSERT INTO ydMemberHistory (
                memberNo, changeType, prevAddress, newAddress, changedBy
            ) VALUES (
                :memberNo, 'HOME', :prevAddress, :newAddress, :changedBy
            )
        """), {
            "memberNo": member_no,
            "prevAddress": old_address or None,
            "newAddress": new_address or None,
            "changedBy": changed_by
        })


@asynccontextmanager
async def lifespan(app: FastAPI):
    # 앱 시작 시 DB 테이블 및 초기 시드 데이터 자동 준비
    async for db in get_db():
        await init_database(db)
        break
    yield


app = FastAPI(title="Yellow Dot - 멀티 모임 & 조직 주소록 플랫폼", lifespan=lifespan)
app.add_middleware(SessionMiddleware, secret_key=SECRET_KEY)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
MEMBER_UPLOAD_DIR = os.path.join(BASE_DIR, "static", "uploads", "members")
DOC_UPLOAD_DIR = os.path.join(BASE_DIR, "static", "uploads", "docs")
os.makedirs(MEMBER_UPLOAD_DIR, exist_ok=True)
os.makedirs(DOC_UPLOAD_DIR, exist_ok=True)
ALLOWED_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp"}
ALLOWED_DOC_EXTS = {
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
    ".hwp", ".hwpx", ".txt", ".md", ".csv", ".zip",
    ".jpg", ".jpeg", ".png", ".gif", ".webp"
}
MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_DOC_BYTES = 20 * 1024 * 1024

app.mount("/static", StaticFiles(directory=os.path.join(BASE_DIR, "static")), name="static")
templates = Jinja2Templates(directory=os.path.join(BASE_DIR, "templates"))
templates.env.globals["ORG_TYPE_LABELS"] = ORG_TYPE_LABELS
templates.env.globals["GROUP_TYPE_LABELS"] = GROUP_TYPE_LABELS


async def get_my_groups(member_no: int, db):
    """회원이 소속된 모든 모임 목록 조회 (즐겨찾기 우선)"""
    q = text("""
        SELECT g.groupNo, g.groupName, g.groupType, g.groupDesc, g.orgNo,
               o.orgName, o.orgType,
               gm.gmId, gm.groupRole, gm.roleTitle, gm.isFavorite,
               (SELECT COUNT(*) FROM ydGroupMember gm2 WHERE gm2.groupNo = g.groupNo AND COALESCE(gm2.attrib, '') NOT LIKE '%XXX%') AS memberCount,
               (SELECT COUNT(*) FROM ydBoard b WHERE b.groupNo = g.groupNo AND COALESCE(b.attrib, '') NOT LIKE '%XXX%') AS boardCount
        FROM ydGroupMember gm
        JOIN ydGroup g ON gm.groupNo = g.groupNo
        LEFT JOIN ydOrganization o ON g.orgNo = o.orgNo
        WHERE gm.memberNo = :memberNo
          AND COALESCE(gm.attrib, '') NOT LIKE '%XXX%'
          AND COALESCE(g.attrib, '') NOT LIKE '%XXX%'
        ORDER BY CASE WHEN gm.isFavorite = 'Y' THEN 0 ELSE 1 END, g.groupNo ASC
    """)
    res = await db.execute(q, {"memberNo": member_no})
    return [dict(r._mapping) for r in res.fetchall()]


def get_session_ctx(request: Request, my_groups=None):
    return {
        "request": request,
        "user_No": request.session.get("user_No"),
        "user_Name": request.session.get("user_Name"),
        "user_Role": request.session.get("user_Role"),
        "active_group_no": request.session.get("active_group_no"),
        "my_groups": my_groups if my_groups is not None else [],
    }


@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    return RedirectResponse(url="/static/favicon.ico")


@app.get("/", response_class=HTMLResponse)
async def login_page(request: Request):
    if request.session.get("user_No"):
        return RedirectResponse(url="/dashboard", status_code=303)
    return templates.TemplateResponse("login/login.html", {"request": request, "error": None})


@app.post("/login")
async def login_submit(
    request: Request,
    loginId: str = Form(...),
    password: str = Form(...),
    db=Depends(get_db)
):
    pw_hashed = hash_pw(password)
    q = text("""
        SELECT memberNo, loginId, password, memberName, role
        FROM ydMember
        WHERE loginId = :loginId AND COALESCE(attrib, '') NOT LIKE '%XXX%'
    """)
    res = await db.execute(q, {"loginId": loginId.strip()})
    user_row = res.fetchone()
    user = dict(user_row._mapping) if user_row else None

    if not user or (user["password"] != pw_hashed and user["password"] != password):
        return templates.TemplateResponse("login/login.html", {
            "request": request,
            "error": "아이디 또는 비밀번호가 올바르지 않습니다."
        }, status_code=401)

    request.session["user_No"] = user["memberNo"]
    request.session["user_Name"] = user["memberName"]
    request.session["user_Role"] = user["role"]

    # 첫 번째 소속 모임을 기본 활성 모임으로 설정
    my_groups = await get_my_groups(user["memberNo"], db)
    if my_groups:
        request.session["active_group_no"] = my_groups[0]["groupNo"]

    return RedirectResponse(url="/dashboard", status_code=303)


@app.get("/logout")
async def logout(request: Request):
    request.session.clear()
    return RedirectResponse(url="/", status_code=303)


@app.get("/privacy", response_class=HTMLResponse)
async def privacy_page(request: Request):
    return templates.TemplateResponse("legal/privacy.html", {
        "request": request,
        "user_No": request.session.get("user_No"),
    })


@app.get("/child-safety", response_class=HTMLResponse)
async def child_safety_page(request: Request):
    return templates.TemplateResponse("legal/child_safety.html", {
        "request": request,
        "user_No": request.session.get("user_No"),
    })


@app.get("/register", response_class=HTMLResponse)
async def register_page(request: Request):
    return templates.TemplateResponse("login/register.html", {"request": request, "error": None})


@app.post("/register")
async def register_submit(
    request: Request,
    loginId: str = Form(...),
    password: str = Form(...),
    memberName: str = Form(...),
    phone: str = Form(""),
    email: str = Form(""),
    db=Depends(get_db)
):
    chk = await db.execute(text("SELECT memberNo FROM ydMember WHERE loginId = :loginId"), {"loginId": loginId.strip()})
    if chk.fetchone():
        return templates.TemplateResponse("login/register.html", {
            "request": request,
            "error": "이미 사용 중인 아이디입니다."
        })

    await db.execute(text("""
        INSERT INTO ydMember (loginId, password, memberName, phone, email, role)
        VALUES (:loginId, :password, :memberName, :phone, :email, 'USER')
    """), {
        "loginId": loginId.strip(),
        "password": hash_pw(password),
        "memberName": memberName.strip(),
        "phone": phone.strip(),
        "email": email.strip()
    })
    await db.commit()
    return RedirectResponse(url="/", status_code=303)


@app.get("/dashboard", response_class=HTMLResponse)
async def dashboard(request: Request, db=Depends(get_db)):
    user_no = request.session.get("user_No")
    if not user_no:
        return RedirectResponse(url="/", status_code=303)

    my_groups = await get_my_groups(user_no, db)

    # 내가 속한 모임들의 최근 소식 / 일정
    recent_boards = []
    if my_groups:
        group_ids = [str(g["groupNo"]) for g in my_groups]
        in_clause = ",".join(group_ids)
        b_res = await db.execute(text(f"""
            SELECT b.boardNo, b.groupNo, b.boardType, b.title, b.eventDate, b.eventLocation,
                   g.groupName, m.memberName AS authorName
            FROM ydBoard b
            JOIN ydGroup g ON b.groupNo = g.groupNo
            LEFT JOIN ydMember m ON b.authorNo = m.memberNo
            WHERE b.groupNo IN ({in_clause}) AND COALESCE(b.attrib, '') NOT LIKE '%XXX%'
            ORDER BY b.boardNo DESC
            LIMIT 8
        """))
        recent_boards = [dict(r._mapping) for r in b_res.fetchall()]

    # 아직 가입하지 않은 공개 모임 추천
    other_groups_res = await db.execute(text("""
        SELECT g.groupNo, g.groupName, g.groupType, g.groupDesc, o.orgName, o.orgType,
               (SELECT COUNT(*) FROM ydGroupMember gm WHERE gm.groupNo = g.groupNo AND COALESCE(gm.attrib, '') NOT LIKE '%XXX%') AS memberCount
        FROM ydGroup g
        LEFT JOIN ydOrganization o ON g.orgNo = o.orgNo
        WHERE g.isPublic = 'Y'
          AND COALESCE(g.attrib, '') NOT LIKE '%XXX%'
          AND g.groupNo NOT IN (
              SELECT groupNo FROM ydGroupMember WHERE memberNo = :memberNo AND COALESCE(attrib, '') NOT LIKE '%XXX%'
          )
        ORDER BY g.groupNo DESC
        LIMIT 6
    """), {"memberNo": user_no})
    explore_groups = [dict(r._mapping) for r in other_groups_res.fetchall()]

    ctx = get_session_ctx(request, my_groups)
    ctx.update({
        "recent_boards": recent_boards,
        "explore_groups": explore_groups,
    })
    return templates.TemplateResponse("dashboard/index.html", ctx)


@app.post("/mygroups/favorite/{groupNo}")
async def toggle_group_favorite(request: Request, groupNo: int, db=Depends(get_db)):
    user_no = request.session.get("user_No")
    if not user_no:
        return JSONResponse({"status": "error", "message": "로그인 필요"}, status_code=401)

    res = await db.execute(text("""
        SELECT gmId, isFavorite FROM ydGroupMember
        WHERE groupNo = :groupNo AND memberNo = :memberNo AND COALESCE(attrib, '') NOT LIKE '%XXX%'
    """), {"groupNo": groupNo, "memberNo": user_no})
    row = res.fetchone()
    if not row:
        return JSONResponse({"status": "error", "message": "소속 모임이 아닙니다."}, status_code=404)

    row_map = row._mapping
    new_fav = "N" if row_map["isFavorite"] == "Y" else "Y"
    await db.execute(text("UPDATE ydGroupMember SET isFavorite = :fav WHERE gmId = :gmId"), {
        "fav": new_fav, "gmId": row_map["gmId"]
    })
    await db.commit()
    return JSONResponse({"status": "success", "isFavorite": new_fav})


@app.get("/groups", response_class=HTMLResponse)
async def group_list(request: Request, orgType: str = "", q: str = "", db=Depends(get_db)):
    user_no = request.session.get("user_No")
    if not user_no:
        return RedirectResponse(url="/", status_code=303)

    my_groups = await get_my_groups(user_no, db)
    my_group_ids = {g["groupNo"] for g in my_groups}

    sql = """
        SELECT g.groupNo, g.groupName, g.groupType, g.groupDesc, g.orgNo, g.isPublic,
               o.orgName, o.orgType,
               (SELECT COUNT(*) FROM ydGroupMember gm WHERE gm.groupNo = g.groupNo AND COALESCE(gm.attrib, '') NOT LIKE '%XXX%') AS memberCount
        FROM ydGroup g
        LEFT JOIN ydOrganization o ON g.orgNo = o.orgNo
        WHERE COALESCE(g.attrib, '') NOT LIKE '%XXX%'
    """
    params = {}
    if orgType:
        sql += " AND o.orgType = :orgType"
        params["orgType"] = orgType
    if q.strip():
        sql += " AND (g.groupName LIKE :kw OR g.groupDesc LIKE :kw OR o.orgName LIKE :kw)"
        params["kw"] = f"%{q.strip()}%"
    sql += " ORDER BY g.groupNo DESC"

    res = await db.execute(text(sql), params)
    all_groups = [dict(r._mapping) for r in res.fetchall()]

    # 조직 목록 (모임 생성 모달용)
    org_res = await db.execute(text("""
        SELECT o.orgNo, o.orgType, o.orgName, p.orgName AS parentName
        FROM ydOrganization o
        LEFT JOIN ydOrganization p ON o.parentOrgNo = p.orgNo
        WHERE COALESCE(o.attrib, '') NOT LIKE '%XXX%'
        ORDER BY o.orgType, o.sortOrder, o.orgNo
    """))
    orgs = [dict(r._mapping) for r in org_res.fetchall()]

    ctx = get_session_ctx(request, my_groups)
    ctx.update({
        "all_groups": all_groups,
        "my_group_ids": my_group_ids,
        "orgs": orgs,
        "filter_orgType": orgType,
        "filter_q": q,
    })
    return templates.TemplateResponse("group/list.html", ctx)


@app.post("/group/create")
async def create_group(
    request: Request,
    groupName: str = Form(...),
    groupType: str = Form("GENERAL"),
    orgNo: str = Form(""),
    groupDesc: str = Form(""),
    myRoleTitle: str = Form("모임장"),
    db=Depends(get_db)
):
    user_no = request.session.get("user_No")
    if not user_no:
        return RedirectResponse(url="/", status_code=303)

    target_org = int(orgNo) if orgNo.strip().isdigit() else None
    res = await db.execute(text("""
        INSERT INTO ydGroup (orgNo, groupType, groupName, groupDesc, isPublic)
        VALUES (:orgNo, :groupType, :groupName, :groupDesc, 'Y')
    """), {
        "orgNo": target_org,
        "groupType": groupType,
        "groupName": groupName.strip(),
        "groupDesc": groupDesc.strip()
    })
    new_group_no = res.lastrowid if hasattr(res, "lastrowid") and res.lastrowid else None
    if not new_group_no:
        id_res = await db.execute(text("SELECT MAX(groupNo) FROM ydGroup"))
        new_group_no = id_res.scalar_one()

    # 생성자를 해당 모임의 관리자(ADMIN)로 자동 가입
    await db.execute(text("""
        INSERT INTO ydGroupMember (groupNo, memberNo, groupRole, roleTitle, isFavorite)
        VALUES (:groupNo, :memberNo, 'ADMIN', :roleTitle, 'Y')
    """), {
        "groupNo": new_group_no,
        "memberNo": user_no,
        "roleTitle": myRoleTitle.strip() or "모임장"
    })
    await db.commit()

    request.session["active_group_no"] = new_group_no
    return RedirectResponse(url=f"/group/{new_group_no}", status_code=303)


@app.post("/groups/join/{groupNo}")
async def join_group(request: Request, groupNo: int, db=Depends(get_db)):
    user_no = request.session.get("user_No")
    if not user_no:
        return RedirectResponse(url="/", status_code=303)

    chk = await db.execute(text("""
        SELECT gmId FROM ydGroupMember
        WHERE groupNo = :groupNo AND memberNo = :memberNo AND COALESCE(attrib, '') NOT LIKE '%XXX%'
    """), {"groupNo": groupNo, "memberNo": user_no})
    if not chk.fetchone():
        await db.execute(text("""
            INSERT INTO ydGroupMember (groupNo, memberNo, groupRole, roleTitle, isFavorite)
            VALUES (:groupNo, :memberNo, 'MEMBER', '정회원', 'N')
        """), {"groupNo": groupNo, "memberNo": user_no})
        await db.commit()

    request.session["active_group_no"] = groupNo
    return RedirectResponse(url=f"/group/{groupNo}", status_code=303)


@app.post("/groups/leave/{groupNo}")
async def leave_group(request: Request, groupNo: int, db=Depends(get_db)):
    user_no = request.session.get("user_No")
    if not user_no:
        return RedirectResponse(url="/", status_code=303)

    await db.execute(text("""
        UPDATE ydGroupMember SET attrib = 'XXXDELXXX'
        WHERE groupNo = :groupNo AND memberNo = :memberNo
    """), {"groupNo": groupNo, "memberNo": user_no})
    await db.commit()
    return RedirectResponse(url="/dashboard", status_code=303)


@app.get("/group/{groupNo}", response_class=HTMLResponse)
async def group_detail(request: Request, groupNo: int, q: str = "", tab: str = "members", db=Depends(get_db)):
    user_no = request.session.get("user_No")
    if not user_no:
        return RedirectResponse(url="/", status_code=303)

    request.session["active_group_no"] = groupNo
    my_groups = await get_my_groups(user_no, db)

    g_res = await db.execute(text("""
        SELECT g.groupNo, g.groupName, g.groupType, g.groupDesc, g.orgNo, g.isPublic,
               o.orgName, o.orgType, p.orgName AS parentOrgName
        FROM ydGroup g
        LEFT JOIN ydOrganization o ON g.orgNo = o.orgNo
        LEFT JOIN ydOrganization p ON o.parentOrgNo = p.orgNo
        WHERE g.groupNo = :groupNo AND COALESCE(g.attrib, '') NOT LIKE '%XXX%'
    """), {"groupNo": groupNo})
    group_row = g_res.fetchone()
    if not group_row:
        raise HTTPException(status_code=404, detail="모임을 찾을 수 없습니다.")
    group = dict(group_row._mapping)

    # 모임 회원 주소록 조회
    m_sql = """
        SELECT gm.gmId, gm.groupRole, gm.roleTitle, gm.memo,
               m.memberNo, m.memberName, m.phone, m.email, m.memberMF,
               m.birthDate, m.birthType, m.address, m.companyName, m.jobTitle,
               m.photoPath, m.cardPath
        FROM ydGroupMember gm
        JOIN ydMember m ON gm.memberNo = m.memberNo
        WHERE gm.groupNo = :groupNo
          AND COALESCE(gm.attrib, '') NOT LIKE '%XXX%'
          AND COALESCE(m.attrib, '') NOT LIKE '%XXX%'
    """
    m_params = {"groupNo": groupNo}
    if q.strip():
        m_sql += " AND (m.memberName LIKE :kw OR m.phone LIKE :kw OR m.companyName LIKE :kw OR gm.roleTitle LIKE :kw)"
        m_params["kw"] = f"%{q.strip()}%"
    m_sql += """
        ORDER BY CASE gm.groupRole WHEN 'ADMIN' THEN 0 WHEN 'STAFF' THEN 1 ELSE 2 END,
                 m.memberName ASC
    """
    m_res = await db.execute(text(m_sql), m_params)
    members = [dict(r._mapping) for r in m_res.fetchall()]

    # 내 해당 모임 멤버십 확인
    my_membership = next((m for m in members if m["memberNo"] == user_no), None)
    my_group_role = my_membership["groupRole"] if my_membership else await get_member_group_role(db, groupNo, user_no)
    can_manage = can_manage_group(request, my_group_role)

    if tab == "fee" and not can_manage:
        raise HTTPException(status_code=403, detail="회비 관리 권한이 없습니다.")

    # 모임 공지/일정 게시판
    b_res = await db.execute(text("""
        SELECT b.boardNo, b.boardType, b.title, b.content, b.eventDate, b.eventLocation, b.regDate,
               m.memberName AS authorName
        FROM ydBoard b
        LEFT JOIN ydMember m ON b.authorNo = m.memberNo
        WHERE b.groupNo = :groupNo AND COALESCE(b.attrib, '') NOT LIKE '%XXX%'
        ORDER BY b.boardNo DESC
    """), {"groupNo": groupNo})
    boards = [dict(r._mapping) for r in b_res.fetchall()]

    # 공지/일정별 참석자 및 참석메모 조회
    attend_res = await db.execute(text("""
        SELECT a.attendNo, a.boardNo, a.memberNo, a.attendStatus, a.attendMemo, a.regDate, a.modDate,
               m.memberName, m.phone, m.companyName
        FROM ydBoardAttend a
        JOIN ydBoard b ON a.boardNo = b.boardNo
        JOIN ydMember m ON a.memberNo = m.memberNo
        WHERE b.groupNo = :groupNo
          AND COALESCE(b.attrib, '') NOT LIKE '%XXX%'
          AND COALESCE(a.attrib, '') NOT LIKE '%XXX%'
          AND COALESCE(m.attrib, '') NOT LIKE '%XXX%'
        ORDER BY CASE a.attendStatus WHEN 'ATTEND' THEN 0 WHEN 'MAYBE' THEN 1 ELSE 2 END,
                 m.memberName ASC
    """), {"groupNo": groupNo})
    attends_by_board = {}
    for ar in attend_res.fetchall():
        amap = dict(ar._mapping)
        attends_by_board.setdefault(amap["boardNo"], []).append(amap)

    for b in boards:
        att_list = attends_by_board.get(b["boardNo"], [])
        b["attends"] = att_list
        b["attendCount"] = sum(1 for a in att_list if a["attendStatus"] == "ATTEND")
        b["maybeCount"] = sum(1 for a in att_list if a["attendStatus"] == "MAYBE")
        b["absentCount"] = sum(1 for a in att_list if a["attendStatus"] == "ABSENT")
        b["myAttend"] = next((a for a in att_list if a["memberNo"] == user_no), None)

    # 회비 관리 내역 (권한자만 조회)
    fees = []
    fee_summary = {"total_income": 0, "total_expense": 0, "balance": 0, "unpaid_amount": 0}
    if can_manage:
        f_res = await db.execute(text("""
            SELECT f.feeNo, f.groupNo, f.memberNo, f.feeType, f.feeTitle, f.amount,
                   f.feeDate, f.payStatus, f.memo, f.regDate,
                   m.memberName
            FROM ydGroupFee f
            LEFT JOIN ydMember m ON f.memberNo = m.memberNo
            WHERE f.groupNo = :groupNo AND COALESCE(f.attrib, '') NOT LIKE '%XXX%'
            ORDER BY f.feeDate DESC, f.feeNo DESC
        """), {"groupNo": groupNo})
        fees = [dict(r._mapping) for r in f_res.fetchall()]
        for f in fees:
            amt = int(f["amount"] or 0)
            if f["feeType"] == "INCOME":
                if f["payStatus"] == "PAID":
                    fee_summary["total_income"] += amt
                else:
                    fee_summary["unpaid_amount"] += amt
            elif f["feeType"] == "EXPENSE" and f["payStatus"] == "PAID":
                fee_summary["total_expense"] += amt
        fee_summary["balance"] = fee_summary["total_income"] - fee_summary["total_expense"]

    # 모임별 회칙 및 기타 문서 조회
    d_res = await db.execute(text("""
        SELECT d.docNo, d.groupNo, d.docType, d.docTypeName, d.title, d.contentType, d.content, d.filePath, d.fileName,
               d.authorNo, d.regDate, d.modDate, m.memberName AS authorName
        FROM ydGroupDoc d
        LEFT JOIN ydMember m ON d.authorNo = m.memberNo
        WHERE d.groupNo = :groupNo AND COALESCE(d.attrib, '') NOT LIKE '%XXX%'
        ORDER BY CASE d.docType WHEN 'RULE' THEN 0 WHEN 'MINUTES' THEN 1 ELSE 2 END,
                 d.docNo DESC
    """), {"groupNo": groupNo})
    docs = [dict(r._mapping) for r in d_res.fetchall()]

    # 모임에 아직 없는 전체 회원 목록 (초대용)
    inv_res = await db.execute(text("""
        SELECT memberNo, memberName, phone, companyName
        FROM ydMember
        WHERE COALESCE(attrib, '') NOT LIKE '%XXX%'
          AND memberNo NOT IN (
              SELECT memberNo FROM ydGroupMember WHERE groupNo = :groupNo AND COALESCE(attrib, '') NOT LIKE '%XXX%'
          )
        ORDER BY memberName
    """), {"groupNo": groupNo})
    invitable_members = [dict(r._mapping) for r in inv_res.fetchall()]

    ctx = get_session_ctx(request, my_groups)
    ctx.update({
        "group": group,
        "members": members,
        "my_membership": my_membership,
        "can_manage_fee": can_manage,
        "boards": boards,
        "docs": docs,
        "fees": fees,
        "fee_summary": fee_summary,
        "invitable_members": invitable_members,
        "filter_q": q,
        "active_tab": tab,
    })
    return templates.TemplateResponse("group/detail.html", ctx)


@app.post("/group/{groupNo}/member/add")
async def add_group_member(
    request: Request,
    groupNo: int,
    memberNo: int = Form(...),
    groupRole: str = Form("MEMBER"),
    roleTitle: str = Form("정회원"),
    db=Depends(get_db)
):
    user_no = request.session.get("user_No")
    if not user_no:
        return RedirectResponse(url="/", status_code=303)

    chk = await db.execute(text("""
        SELECT gmId FROM ydGroupMember
        WHERE groupNo = :groupNo AND memberNo = :memberNo AND COALESCE(attrib, '') NOT LIKE '%XXX%'
    """), {"groupNo": groupNo, "memberNo": memberNo})
    if not chk.fetchone():
        await db.execute(text("""
            INSERT INTO ydGroupMember (groupNo, memberNo, groupRole, roleTitle)
            VALUES (:groupNo, :memberNo, :groupRole, :roleTitle)
        """), {
            "groupNo": groupNo,
            "memberNo": memberNo,
            "groupRole": groupRole,
            "roleTitle": roleTitle.strip() or "정회원"
        })
        await db.commit()

    return RedirectResponse(url=f"/group/{groupNo}", status_code=303)


@app.post("/group/{groupNo}/member/role")
async def update_group_member_role(
    request: Request,
    groupNo: int,
    gmId: int = Form(...),
    groupRole: str = Form("MEMBER"),
    roleTitle: str = Form("정회원"),
    db=Depends(get_db)
):
    user_no = request.session.get("user_No")
    if not user_no:
        return RedirectResponse(url="/", status_code=303)

    await db.execute(text("""
        UPDATE ydGroupMember SET groupRole = :groupRole, roleTitle = :roleTitle
        WHERE gmId = :gmId AND groupNo = :groupNo
    """), {"groupRole": groupRole, "roleTitle": roleTitle.strip(), "gmId": gmId, "groupNo": groupNo})
    await db.commit()
    return RedirectResponse(url=f"/group/{groupNo}", status_code=303)


@app.post("/group/{groupNo}/board/add")
async def add_group_board(
    request: Request,
    groupNo: int,
    boardType: str = Form("NOTICE"),
    title: str = Form(...),
    content: str = Form(""),
    eventDate: str = Form(""),
    eventLocation: str = Form(""),
    db=Depends(get_db)
):
    user_no = request.session.get("user_No")
    if not user_no:
        return RedirectResponse(url="/", status_code=303)

    await create_board_record(
        db,
        group_no=groupNo,
        board_type=boardType,
        title=title,
        content=content,
        event_date=eventDate,
        event_location=eventLocation,
        author_no=user_no,
    )
    await db.commit()
    return RedirectResponse(url=f"/group/{groupNo}?tab=board", status_code=303)


@app.post("/group/{groupNo}/board/{boardNo}/attend")
async def save_board_attend(
    request: Request,
    groupNo: int,
    boardNo: int,
    attendStatus: str = Form("ATTEND"),
    attendMemo: str = Form(""),
    memberNo: str = Form(""),
    db=Depends(get_db)
):
    user_no = request.session.get("user_No")
    if not user_no:
        return RedirectResponse(url="/", status_code=303)

    target_member_no = int(memberNo) if memberNo.strip().isdigit() else user_no
    if target_member_no != user_no:
        my_role = await get_member_group_role(db, groupNo, user_no)
        if not can_manage_group(request, my_role):
            raise HTTPException(status_code=403, detail="다른 회원의 참석 정보를 수정할 권한이 없습니다.")

    clean_status = attendStatus if attendStatus in ("ATTEND", "MAYBE", "ABSENT") else "ATTEND"
    clean_memo = attendMemo.strip()

    chk = await db.execute(text("""
        SELECT attendNo FROM ydBoardAttend
        WHERE boardNo = :boardNo AND memberNo = :memberNo AND COALESCE(attrib, '') NOT LIKE '%XXX%'
    """), {"boardNo": boardNo, "memberNo": target_member_no})
    row = chk.fetchone()
    if row:
        await db.execute(text("""
            UPDATE ydBoardAttend
            SET attendStatus = :attendStatus, attendMemo = :attendMemo, modDate = CURRENT_TIMESTAMP
            WHERE attendNo = :attendNo
        """), {
            "attendStatus": clean_status,
            "attendMemo": clean_memo,
            "attendNo": row._mapping["attendNo"]
        })
    else:
        await db.execute(text("""
            INSERT INTO ydBoardAttend (boardNo, memberNo, attendStatus, attendMemo)
            VALUES (:boardNo, :memberNo, :attendStatus, :attendMemo)
        """), {
            "boardNo": boardNo,
            "memberNo": target_member_no,
            "attendStatus": clean_status,
            "attendMemo": clean_memo
        })
    await db.commit()
    return RedirectResponse(url=f"/group/{groupNo}?tab=board", status_code=303)


@app.post("/group/{groupNo}/board/{boardNo}/attend/delete")
async def delete_board_attend(
    request: Request,
    groupNo: int,
    boardNo: int,
    attendNo: int = Form(...),
    db=Depends(get_db)
):
    user_no = request.session.get("user_No")
    if not user_no:
        return RedirectResponse(url="/", status_code=303)

    res = await db.execute(text("""
        SELECT memberNo FROM ydBoardAttend
        WHERE attendNo = :attendNo AND boardNo = :boardNo AND COALESCE(attrib, '') NOT LIKE '%XXX%'
    """), {"attendNo": attendNo, "boardNo": boardNo})
    row = res.fetchone()
    if row:
        if row._mapping["memberNo"] != user_no:
            my_role = await get_member_group_role(db, groupNo, user_no)
            if not can_manage_group(request, my_role):
                raise HTTPException(status_code=403, detail="참석 정보를 삭제할 권한이 없습니다.")
        await db.execute(text("""
            UPDATE ydBoardAttend SET attrib = 'XXX0000000', modDate = CURRENT_TIMESTAMP
            WHERE attendNo = :attendNo
        """), {"attendNo": attendNo})
        await db.commit()
    return RedirectResponse(url=f"/group/{groupNo}?tab=board", status_code=303)


@app.post("/group/{groupNo}/fee/add")
async def add_group_fee(
    request: Request,
    groupNo: int,
    feeType: str = Form("INCOME"),
    feeTitle: str = Form(...),
    amount: int = Form(...),
    feeDate: str = Form(...),
    payStatus: str = Form("PAID"),
    memberNo: str = Form(""),
    memo: str = Form(""),
    db=Depends(get_db)
):
    user_no = request.session.get("user_No")
    if not user_no:
        return RedirectResponse(url="/", status_code=303)

    my_role = await get_member_group_role(db, groupNo, user_no)
    if not can_manage_group(request, my_role):
        raise HTTPException(status_code=403, detail="회비 관리 권한이 없습니다.")

    target_member = int(memberNo) if memberNo.strip().isdigit() else None
    await db.execute(text("""
        INSERT INTO ydGroupFee (
            groupNo, memberNo, feeType, feeTitle, amount, feeDate, payStatus, memo, createdBy
        ) VALUES (
            :groupNo, :memberNo, :feeType, :feeTitle, :amount, :feeDate, :payStatus, :memo, :createdBy
        )
    """), {
        "groupNo": groupNo,
        "memberNo": target_member,
        "feeType": feeType if feeType in ("INCOME", "EXPENSE") else "INCOME",
        "feeTitle": feeTitle.strip(),
        "amount": max(0, amount),
        "feeDate": feeDate.strip(),
        "payStatus": payStatus if payStatus in ("PAID", "UNPAID") else "PAID",
        "memo": memo.strip(),
        "createdBy": user_no
    })
    await db.commit()
    return RedirectResponse(url=f"/group/{groupNo}?tab=fee", status_code=303)


@app.post("/group/{groupNo}/fee/toggle")
async def toggle_group_fee(
    request: Request,
    groupNo: int,
    feeNo: int = Form(...),
    db=Depends(get_db)
):
    user_no = request.session.get("user_No")
    if not user_no:
        return RedirectResponse(url="/", status_code=303)

    my_role = await get_member_group_role(db, groupNo, user_no)
    if not can_manage_group(request, my_role):
        raise HTTPException(status_code=403, detail="회비 관리 권한이 없습니다.")

    res = await db.execute(text("""
        SELECT payStatus FROM ydGroupFee
        WHERE feeNo = :feeNo AND groupNo = :groupNo AND COALESCE(attrib, '') NOT LIKE '%XXX%'
    """), {"feeNo": feeNo, "groupNo": groupNo})
    row = res.fetchone()
    if row:
        new_status = "UNPAID" if row._mapping["payStatus"] == "PAID" else "PAID"
        await db.execute(text("UPDATE ydGroupFee SET payStatus = :status WHERE feeNo = :feeNo"), {
            "status": new_status, "feeNo": feeNo
        })
        await db.commit()
    return RedirectResponse(url=f"/group/{groupNo}?tab=fee", status_code=303)


@app.post("/group/{groupNo}/fee/delete")
async def delete_group_fee(
    request: Request,
    groupNo: int,
    feeNo: int = Form(...),
    db=Depends(get_db)
):
    user_no = request.session.get("user_No")
    if not user_no:
        return RedirectResponse(url="/", status_code=303)

    my_role = await get_member_group_role(db, groupNo, user_no)
    if not can_manage_group(request, my_role):
        raise HTTPException(status_code=403, detail="회비 관리 권한이 없습니다.")

    await db.execute(text("""
        UPDATE ydGroupFee SET attrib = 'XXX0000000'
        WHERE feeNo = :feeNo AND groupNo = :groupNo
    """), {"feeNo": feeNo, "groupNo": groupNo})
    await db.commit()
    return RedirectResponse(url=f"/group/{groupNo}?tab=fee", status_code=303)


@app.post("/group/{groupNo}/doc/add")
async def add_group_doc(
    request: Request,
    groupNo: int,
    docType: str = Form("RULE"),
    docTypeName: str = Form(""),
    title: str = Form(...),
    contentType: str = Form("TEXT"),
    content: str = Form(""),
    docFile: Optional[UploadFile] = File(None),
    db=Depends(get_db)
):
    user_no = request.session.get("user_No")
    if not user_no:
        return RedirectResponse(url="/", status_code=303)

    my_role = await get_member_group_role(db, groupNo, user_no)
    if not my_role and request.session.get("user_Role") != "ADMIN":
        raise HTTPException(status_code=403, detail="모임 회원만 문서를 등록할 수 있습니다.")

    d_type = docType if docType in ("RULE", "MINUTES", "ETC") else "RULE"
    d_type_name = (docTypeName.strip()[:50] or None) if d_type == "ETC" else None
    c_type = "HTML" if contentType == "HTML" else "TEXT"
    clean_content = sanitize_doc_html(content.strip()) if c_type == "HTML" else content.strip()
    file_path, file_name = await save_group_doc_file(docFile, groupNo)
    await db.execute(text("""
        INSERT INTO ydGroupDoc (groupNo, docType, docTypeName, title, contentType, content, filePath, fileName, authorNo)
        VALUES (:groupNo, :docType, :docTypeName, :title, :contentType, :content, :filePath, :fileName, :authorNo)
    """), {
        "groupNo": groupNo,
        "docType": d_type,
        "docTypeName": d_type_name,
        "title": title.strip(),
        "contentType": c_type,
        "content": clean_content,
        "filePath": file_path,
        "fileName": file_name,
        "authorNo": user_no
    })
    await db.commit()
    return RedirectResponse(url=f"/group/{groupNo}?tab=docs", status_code=303)


@app.post("/group/{groupNo}/doc/update")
async def update_group_doc(
    request: Request,
    groupNo: int,
    docNo: int = Form(...),
    docType: str = Form("RULE"),
    docTypeName: str = Form(""),
    title: str = Form(...),
    contentType: str = Form("TEXT"),
    content: str = Form(""),
    removeFile: str = Form(""),
    docFile: Optional[UploadFile] = File(None),
    db=Depends(get_db)
):
    user_no = request.session.get("user_No")
    if not user_no:
        return RedirectResponse(url="/", status_code=303)

    res = await db.execute(text("""
        SELECT authorNo, filePath, fileName FROM ydGroupDoc
        WHERE docNo = :docNo AND groupNo = :groupNo AND COALESCE(attrib, '') NOT LIKE '%XXX%'
    """), {"docNo": docNo, "groupNo": groupNo})
    row = res.fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="문서를 찾을 수 없습니다.")

    row_map = row._mapping
    my_role = await get_member_group_role(db, groupNo, user_no)
    if row_map["authorNo"] != user_no and not can_manage_group(request, my_role):
        raise HTTPException(status_code=403, detail="문서를 수정할 권한이 없습니다.")

    new_path = row_map["filePath"]
    new_name = row_map["fileName"]
    if removeFile == "1" and new_path:
        delete_group_doc_file(new_path)
        new_path = None
        new_name = None

    uploaded_path, uploaded_name = await save_group_doc_file(docFile, groupNo)
    if uploaded_path:
        if new_path and new_path != uploaded_path:
            delete_group_doc_file(new_path)
        new_path = uploaded_path
        new_name = uploaded_name

    d_type = docType if docType in ("RULE", "MINUTES", "ETC") else "RULE"
    d_type_name = (docTypeName.strip()[:50] or None) if d_type == "ETC" else None
    c_type = "HTML" if contentType == "HTML" else "TEXT"
    clean_content = sanitize_doc_html(content.strip()) if c_type == "HTML" else content.strip()
    await db.execute(text("""
        UPDATE ydGroupDoc
        SET docType = :docType, docTypeName = :docTypeName, title = :title, contentType = :contentType, content = :content,
            filePath = :filePath, fileName = :fileName, modDate = CURRENT_TIMESTAMP
        WHERE docNo = :docNo AND groupNo = :groupNo
    """), {
        "docType": d_type,
        "docTypeName": d_type_name,
        "title": title.strip(),
        "contentType": c_type,
        "content": clean_content,
        "filePath": new_path,
        "fileName": new_name,
        "docNo": docNo,
        "groupNo": groupNo
    })
    await db.commit()
    return RedirectResponse(url=f"/group/{groupNo}?tab=docs", status_code=303)


@app.post("/group/{groupNo}/doc/delete")
async def delete_group_doc(
    request: Request,
    groupNo: int,
    docNo: int = Form(...),
    db=Depends(get_db)
):
    user_no = request.session.get("user_No")
    if not user_no:
        return RedirectResponse(url="/", status_code=303)

    res = await db.execute(text("""
        SELECT authorNo FROM ydGroupDoc
        WHERE docNo = :docNo AND groupNo = :groupNo AND COALESCE(attrib, '') NOT LIKE '%XXX%'
    """), {"docNo": docNo, "groupNo": groupNo})
    row = res.fetchone()
    if row:
        my_role = await get_member_group_role(db, groupNo, user_no)
        if row._mapping["authorNo"] != user_no and not can_manage_group(request, my_role):
            raise HTTPException(status_code=403, detail="문서를 삭제할 권한이 없습니다.")
        await db.execute(text("""
            UPDATE ydGroupDoc SET attrib = 'XXX0000000', modDate = CURRENT_TIMESTAMP
            WHERE docNo = :docNo AND groupNo = :groupNo
        """), {"docNo": docNo, "groupNo": groupNo})
        await db.commit()
    return RedirectResponse(url=f"/group/{groupNo}?tab=docs", status_code=303)


@app.get("/orgs", response_class=HTMLResponse)
async def org_list(request: Request, orgType: str = "", db=Depends(get_db)):
    user_no = request.session.get("user_No")
    if not user_no:
        return RedirectResponse(url="/", status_code=303)

    my_groups = await get_my_groups(user_no, db)

    sql = """
        SELECT o.orgNo, o.orgType, o.parentOrgNo, o.orgName, o.orgDesc, o.sortOrder,
               p.orgName AS parentName,
               (SELECT COUNT(*) FROM ydGroup g WHERE g.orgNo = o.orgNo AND COALESCE(g.attrib, '') NOT LIKE '%XXX%') AS groupCount
        FROM ydOrganization o
        LEFT JOIN ydOrganization p ON o.parentOrgNo = p.orgNo
        WHERE COALESCE(o.attrib, '') NOT LIKE '%XXX%'
    """
    params = {}
    if orgType:
        sql += " AND o.orgType = :orgType"
        params["orgType"] = orgType
    sql += " ORDER BY o.orgType, o.sortOrder, o.orgNo"

    res = await db.execute(text(sql), params)
    orgs = [dict(r._mapping) for r in res.fetchall()]

    # 상위 조직 선택용 전체 목록
    all_res = await db.execute(text("""
        SELECT orgNo, orgType, orgName FROM ydOrganization
        WHERE COALESCE(attrib, '') NOT LIKE '%XXX%'
        ORDER BY orgType, orgName
    """))
    parent_candidates = [dict(r._mapping) for r in all_res.fetchall()]

    ctx = get_session_ctx(request, my_groups)
    ctx.update({
        "orgs": orgs,
        "parent_candidates": parent_candidates,
        "filter_orgType": orgType,
    })
    return templates.TemplateResponse("org/list.html", ctx)


@app.post("/orgs/add")
async def org_add(
    request: Request,
    orgType: str = Form(...),
    parentOrgNo: str = Form(""),
    orgName: str = Form(...),
    orgDesc: str = Form(""),
    db=Depends(get_db)
):
    user_no = request.session.get("user_No")
    if not user_no:
        return RedirectResponse(url="/", status_code=303)

    p_no = int(parentOrgNo) if parentOrgNo.strip().isdigit() else None
    await db.execute(text("""
        INSERT INTO ydOrganization (orgType, parentOrgNo, orgName, orgDesc)
        VALUES (:orgType, :parentOrgNo, :orgName, :orgDesc)
    """), {
        "orgType": orgType,
        "parentOrgNo": p_no,
        "orgName": orgName.strip(),
        "orgDesc": orgDesc.strip()
    })
    await db.commit()
    return RedirectResponse(url="/orgs", status_code=303)


@app.get("/profile", response_class=HTMLResponse)
async def profile_page(request: Request, saved: str = "", db=Depends(get_db)):
    user_no = request.session.get("user_No")
    if not user_no:
        return RedirectResponse(url="/", status_code=303)

    my_groups = await get_my_groups(user_no, db)
    res = await db.execute(text("SELECT * FROM ydMember WHERE memberNo = :memberNo"), {"memberNo": user_no})
    me = dict(res.fetchone()._mapping)

    hist_res = await db.execute(text("""
        SELECT historyNo, changeType, prevCompanyName, newCompanyName,
               prevJobTitle, newJobTitle, prevAddress, newAddress, changeDate
        FROM ydMemberHistory
        WHERE memberNo = :memberNo AND COALESCE(attrib, '') NOT LIKE '%XXX%'
        ORDER BY changeDate DESC, historyNo DESC
        LIMIT 20
    """), {"memberNo": user_no})
    histories = [dict(r._mapping) for r in hist_res.fetchall()]

    ctx = get_session_ctx(request, my_groups)
    ctx.update({"me": me, "saved": saved, "histories": histories})
    return templates.TemplateResponse("member/profile.html", ctx)


@app.post("/profile/save")
async def profile_save(
    request: Request,
    memberName: str = Form(...),
    phone: str = Form(""),
    email: str = Form(""),
    memberMF: str = Form("M"),
    birthDate: str = Form(""),
    birthType: str = Form("S"),
    address: str = Form(""),
    companyName: str = Form(""),
    jobTitle: str = Form(""),
    removePhoto: str = Form(""),
    removeCard: str = Form(""),
    photoFile: Optional[UploadFile] = File(None),
    cardFile: Optional[UploadFile] = File(None),
    db=Depends(get_db)
):
    user_no = request.session.get("user_No")
    if not user_no:
        return RedirectResponse(url="/", status_code=303)

    new_address = address.strip()
    new_company = companyName.strip()
    new_job = jobTitle.strip()

    await record_member_history(db, user_no, new_company, new_job, new_address, user_no)
    new_photo, new_card = await resolve_member_images(db, user_no, photoFile, cardFile, removePhoto, removeCard)

    await db.execute(text("""
        UPDATE ydMember
        SET memberName = :memberName, phone = :phone, email = :email,
            memberMF = :memberMF, birthDate = :birthDate, birthType = :birthType,
            address = :address, companyName = :companyName, jobTitle = :jobTitle,
            photoPath = :photoPath, cardPath = :cardPath,
            modDate = CURRENT_TIMESTAMP
        WHERE memberNo = :memberNo
    """), {
        "memberName": memberName.strip(),
        "phone": phone.strip(),
        "email": email.strip(),
        "memberMF": memberMF,
        "birthDate": birthDate.strip(),
        "birthType": birthType,
        "address": new_address,
        "companyName": new_company,
        "jobTitle": new_job,
        "photoPath": new_photo,
        "cardPath": new_card,
        "memberNo": user_no
    })
    await db.commit()
    request.session["user_Name"] = memberName.strip()
    return RedirectResponse(url="/profile?saved=1", status_code=303)


# ==================== 관리자 기초자료 생성 및 관리 ====================

@app.get("/admin", response_class=HTMLResponse)
async def admin_page(
    request: Request,
    tab: str = "members",
    q: str = "",
    msg: str = "",
    err: str = "",
    db=Depends(get_db)
):
    user_no = require_admin(request)
    if not user_no:
        return RedirectResponse(url="/", status_code=303)

    my_groups = await get_my_groups(user_no, db)

    # 1. 전체 회원 목록
    m_sql = """
        SELECT memberNo, loginId, memberName, phone, email, memberMF,
               birthDate, birthType, address, companyName, jobTitle,
               photoPath, cardPath, role, regDate, modDate
        FROM ydMember
        WHERE COALESCE(attrib, '') NOT LIKE '%XXX%'
    """
    m_params = {}
    if q.strip():
        m_sql += " AND (loginId LIKE :kw OR memberName LIKE :kw OR phone LIKE :kw OR companyName LIKE :kw OR address LIKE :kw)"
        m_params["kw"] = f"%{q.strip()}%"
    m_sql += " ORDER BY memberNo DESC"
    m_res = await db.execute(text(m_sql), m_params)
    members = [dict(r._mapping) for r in m_res.fetchall()]

    # 모임 개설 시 모임장 지정용 전체 활성 회원 (검색어 무관)
    all_members_res = await db.execute(text("""
        SELECT memberNo, loginId, memberName, companyName
        FROM ydMember
        WHERE COALESCE(attrib, '') NOT LIKE '%XXX%'
        ORDER BY memberName
    """))
    all_members = [dict(r._mapping) for r in all_members_res.fetchall()]

    # 2. 전체 모임 목록
    g_sql = """
        SELECT g.groupNo, g.orgNo, g.groupType, g.groupName, g.groupDesc, g.isPublic, g.regDate,
               o.orgName,
               (SELECT COUNT(*) FROM ydGroupMember gm WHERE gm.groupNo = g.groupNo AND COALESCE(gm.attrib, '') NOT LIKE '%XXX%') AS memberCount,
               (SELECT COUNT(*) FROM ydBoard b WHERE b.groupNo = g.groupNo AND COALESCE(b.attrib, '') NOT LIKE '%XXX%') AS boardCount
        FROM ydGroup g
        LEFT JOIN ydOrganization o ON g.orgNo = o.orgNo
        WHERE COALESCE(g.attrib, '') NOT LIKE '%XXX%'
    """
    g_params = {}
    if q.strip():
        g_sql += " AND (g.groupName LIKE :kw OR g.groupDesc LIKE :kw OR o.orgName LIKE :kw)"
        g_params["kw"] = f"%{q.strip()}%"
    g_sql += " ORDER BY g.groupNo DESC"
    g_res = await db.execute(text(g_sql), g_params)
    groups = [dict(r._mapping) for r in g_res.fetchall()]

    # 3. 전체 조직 목록
    o_res = await db.execute(text("""
        SELECT o.orgNo, o.orgType, o.parentOrgNo, o.orgName, o.orgDesc, o.sortOrder,
               p.orgName AS parentName,
               (SELECT COUNT(*) FROM ydGroup g WHERE g.orgNo = o.orgNo AND COALESCE(g.attrib, '') NOT LIKE '%XXX%') AS groupCount
        FROM ydOrganization o
        LEFT JOIN ydOrganization p ON o.parentOrgNo = p.orgNo
        WHERE COALESCE(o.attrib, '') NOT LIKE '%XXX%'
        ORDER BY o.sortOrder, o.orgNo
    """))
    orgs = [dict(r._mapping) for r in o_res.fetchall()]

    ctx = get_session_ctx(request, my_groups)
    ctx.update({
        "tab": tab,
        "q": q,
        "msg": msg,
        "err": err,
        "members": members,
        "all_members": all_members,
        "groups": groups,
        "orgs": orgs
    })
    return templates.TemplateResponse("admin/index.html", ctx)


@app.post("/admin/member/create")
async def admin_member_create(
    request: Request,
    loginId: str = Form(...),
    password: str = Form(...),
    memberName: str = Form(...),
    phone: str = Form(""),
    email: str = Form(""),
    memberMF: str = Form("M"),
    birthDate: str = Form(""),
    birthType: str = Form("S"),
    companyName: str = Form(""),
    jobTitle: str = Form(""),
    address: str = Form(""),
    role: str = Form("USER"),
    photoFile: Optional[UploadFile] = File(None),
    cardFile: Optional[UploadFile] = File(None),
    db=Depends(get_db)
):
    user_no = require_admin(request)
    if not user_no:
        return RedirectResponse(url="/", status_code=303)

    new_member_no = await create_member_record(
        db,
        login_id=loginId,
        password=password,
        member_name=memberName,
        phone=phone,
        email=email,
        member_mf=memberMF,
        birth_date=birthDate,
        birth_type=birthType,
        address=address,
        company_name=companyName,
        job_title=jobTitle,
        role=role,
    )
    if new_member_no is None:
        return RedirectResponse(url="/admin?tab=members&err=duplicate_id", status_code=303)

    photo_path = await save_member_image(photoFile, "photo", new_member_no)
    card_path = await save_member_image(cardFile, "card", new_member_no)
    if photo_path or card_path:
        await db.execute(text("""
            UPDATE ydMember SET photoPath = :photoPath, cardPath = :cardPath
            WHERE memberNo = :memberNo
        """), {"photoPath": photo_path, "cardPath": card_path, "memberNo": new_member_no})

    await db.commit()
    return RedirectResponse(url="/admin?tab=members&msg=member_created", status_code=303)


@app.post("/admin/member/update")
async def admin_member_update(
    request: Request,
    memberNo: int = Form(...),
    memberName: str = Form(...),
    password: str = Form(""),
    phone: str = Form(""),
    email: str = Form(""),
    memberMF: str = Form("M"),
    birthDate: str = Form(""),
    birthType: str = Form("S"),
    companyName: str = Form(""),
    jobTitle: str = Form(""),
    address: str = Form(""),
    role: str = Form("USER"),
    removePhoto: str = Form(""),
    removeCard: str = Form(""),
    photoFile: Optional[UploadFile] = File(None),
    cardFile: Optional[UploadFile] = File(None),
    db=Depends(get_db)
):
    user_no = require_admin(request)
    if not user_no:
        return RedirectResponse(url="/", status_code=303)

    new_company = companyName.strip()
    new_job = jobTitle.strip()
    new_address = address.strip()
    await record_member_history(db, memberNo, new_company, new_job, new_address, user_no)
    new_photo, new_card = await resolve_member_images(db, memberNo, photoFile, cardFile, removePhoto, removeCard)

    params = {
        "memberName": memberName.strip(),
        "phone": phone.strip(),
        "email": email.strip(),
        "memberMF": memberMF,
        "birthDate": birthDate.strip(),
        "birthType": birthType,
        "address": new_address,
        "companyName": new_company,
        "jobTitle": new_job,
        "photoPath": new_photo,
        "cardPath": new_card,
        "role": role if role in ("USER", "ADMIN") else "USER",
        "memberNo": memberNo
    }
    if password.strip():
        params["password"] = hash_pw(password.strip())
        await db.execute(text("""
            UPDATE ydMember
            SET memberName = :memberName, password = :password, phone = :phone, email = :email,
                memberMF = :memberMF, birthDate = :birthDate, birthType = :birthType,
                address = :address, companyName = :companyName, jobTitle = :jobTitle,
                photoPath = :photoPath, cardPath = :cardPath,
                role = :role, modDate = CURRENT_TIMESTAMP
            WHERE memberNo = :memberNo
        """), params)
    else:
        await db.execute(text("""
            UPDATE ydMember
            SET memberName = :memberName, phone = :phone, email = :email,
                memberMF = :memberMF, birthDate = :birthDate, birthType = :birthType,
                address = :address, companyName = :companyName, jobTitle = :jobTitle,
                photoPath = :photoPath, cardPath = :cardPath,
                role = :role, modDate = CURRENT_TIMESTAMP
            WHERE memberNo = :memberNo
        """), params)
    await db.commit()
    return RedirectResponse(url="/admin?tab=members&msg=member_updated", status_code=303)


@app.post("/admin/member/delete")
async def admin_member_delete(
    request: Request,
    memberNo: int = Form(...),
    db=Depends(get_db)
):
    user_no = require_admin(request)
    if not user_no:
        return RedirectResponse(url="/", status_code=303)
    if memberNo == user_no:
        return RedirectResponse(url="/admin?tab=members&err=cannot_delete_self", status_code=303)

    await db.execute(text("""
        UPDATE ydMember SET attrib = 'XXX0000000', modDate = CURRENT_TIMESTAMP
        WHERE memberNo = :memberNo
    """), {"memberNo": memberNo})
    await db.commit()
    return RedirectResponse(url="/admin?tab=members&msg=member_deleted", status_code=303)


@app.post("/admin/group/create")
async def admin_group_create(
    request: Request,
    groupName: str = Form(...),
    groupType: str = Form("GENERAL"),
    orgNo: str = Form(""),
    groupDesc: str = Form(""),
    isPublic: str = Form("Y"),
    ownerMemberNo: str = Form(""),
    ownerRoleTitle: str = Form("모임장"),
    db=Depends(get_db)
):
    user_no = require_admin(request)
    if not user_no:
        return RedirectResponse(url="/", status_code=303)

    target_org = int(orgNo) if orgNo.strip().isdigit() else None
    res = await db.execute(text("""
        INSERT INTO ydGroup (orgNo, groupType, groupName, groupDesc, isPublic)
        VALUES (:orgNo, :groupType, :groupName, :groupDesc, :isPublic)
    """), {
        "orgNo": target_org,
        "groupType": groupType,
        "groupName": groupName.strip(),
        "groupDesc": groupDesc.strip(),
        "isPublic": "N" if isPublic == "N" else "Y"
    })
    new_group_no = res.lastrowid if hasattr(res, "lastrowid") and res.lastrowid else None
    if not new_group_no:
        id_res = await db.execute(text("SELECT MAX(groupNo) FROM ydGroup"))
        new_group_no = id_res.scalar_one()

    # 지정된 모임장이 있으면 해당 회원을 ADMIN으로 배정 (미지정 시 배정 안 함)
    if ownerMemberNo.strip().isdigit():
        await db.execute(text("""
            INSERT INTO ydGroupMember (groupNo, memberNo, groupRole, roleTitle, isFavorite)
            VALUES (:groupNo, :memberNo, 'ADMIN', :roleTitle, 'Y')
        """), {
            "groupNo": new_group_no,
            "memberNo": int(ownerMemberNo.strip()),
            "roleTitle": ownerRoleTitle.strip() or "모임장"
        })

    await db.commit()
    return RedirectResponse(url="/admin?tab=groups&msg=group_created", status_code=303)


@app.post("/admin/group/update")
async def admin_group_update(
    request: Request,
    groupNo: int = Form(...),
    groupName: str = Form(...),
    groupType: str = Form("GENERAL"),
    orgNo: str = Form(""),
    groupDesc: str = Form(""),
    isPublic: str = Form("Y"),
    db=Depends(get_db)
):
    user_no = require_admin(request)
    if not user_no:
        return RedirectResponse(url="/", status_code=303)

    target_org = int(orgNo) if orgNo.strip().isdigit() else None
    await db.execute(text("""
        UPDATE ydGroup
        SET orgNo = :orgNo, groupType = :groupType, groupName = :groupName,
            groupDesc = :groupDesc, isPublic = :isPublic
        WHERE groupNo = :groupNo
    """), {
        "orgNo": target_org,
        "groupType": groupType,
        "groupName": groupName.strip(),
        "groupDesc": groupDesc.strip(),
        "isPublic": "N" if isPublic == "N" else "Y",
        "groupNo": groupNo
    })
    await db.commit()
    return RedirectResponse(url="/admin?tab=groups&msg=group_updated", status_code=303)


@app.post("/admin/group/delete")
async def admin_group_delete(
    request: Request,
    groupNo: int = Form(...),
    db=Depends(get_db)
):
    user_no = require_admin(request)
    if not user_no:
        return RedirectResponse(url="/", status_code=303)

    await db.execute(text("UPDATE ydGroup SET attrib = 'XXX0000000' WHERE groupNo = :groupNo"), {"groupNo": groupNo})
    await db.commit()
    return RedirectResponse(url="/admin?tab=groups&msg=group_deleted", status_code=303)


@app.post("/admin/org/create")
async def admin_org_create(
    request: Request,
    orgType: str = Form("REGION"),
    parentOrgNo: str = Form(""),
    orgName: str = Form(...),
    orgDesc: str = Form(""),
    sortOrder: int = Form(1),
    db=Depends(get_db)
):
    user_no = require_admin(request)
    if not user_no:
        return RedirectResponse(url="/", status_code=303)

    parent_no = int(parentOrgNo) if parentOrgNo.strip().isdigit() else None
    await db.execute(text("""
        INSERT INTO ydOrganization (orgType, parentOrgNo, orgName, orgDesc, sortOrder)
        VALUES (:orgType, :parentOrgNo, :orgName, :orgDesc, :sortOrder)
    """), {
        "orgType": orgType,
        "parentOrgNo": parent_no,
        "orgName": orgName.strip(),
        "orgDesc": orgDesc.strip(),
        "sortOrder": sortOrder
    })
    await db.commit()
    return RedirectResponse(url="/admin?tab=orgs&msg=org_created", status_code=303)


@app.post("/admin/org/update")
async def admin_org_update(
    request: Request,
    orgNo: int = Form(...),
    orgType: str = Form("REGION"),
    parentOrgNo: str = Form(""),
    orgName: str = Form(...),
    orgDesc: str = Form(""),
    sortOrder: int = Form(1),
    db=Depends(get_db)
):
    user_no = require_admin(request)
    if not user_no:
        return RedirectResponse(url="/", status_code=303)

    parent_no = int(parentOrgNo) if parentOrgNo.strip().isdigit() and int(parentOrgNo) != orgNo else None
    await db.execute(text("""
        UPDATE ydOrganization
        SET orgType = :orgType, parentOrgNo = :parentOrgNo, orgName = :orgName,
            orgDesc = :orgDesc, sortOrder = :sortOrder
        WHERE orgNo = :orgNo
    """), {
        "orgType": orgType,
        "parentOrgNo": parent_no,
        "orgName": orgName.strip(),
        "orgDesc": orgDesc.strip(),
        "sortOrder": sortOrder,
        "orgNo": orgNo
    })
    await db.commit()
    return RedirectResponse(url="/admin?tab=orgs&msg=org_updated", status_code=303)


@app.post("/admin/org/delete")
async def admin_org_delete(
    request: Request,
    orgNo: int = Form(...),
    db=Depends(get_db)
):
    user_no = require_admin(request)
    if not user_no:
        return RedirectResponse(url="/", status_code=303)

    await db.execute(text("UPDATE ydOrganization SET attrib = 'XXX0000000' WHERE orgNo = :orgNo"), {"orgNo": orgNo})
    await db.commit()
    return RedirectResponse(url="/admin?tab=orgs&msg=org_deleted", status_code=303)


# ==================== 앱 연동용 REST API ====================

class UserCreateApiRequest(BaseModel):
    loginId: str
    password: str
    memberName: str
    phone: str = ""
    email: str = ""
    memberMF: str = "M"
    birthDate: str = ""
    birthType: str = "S"
    address: str = ""
    companyName: str = ""
    jobTitle: str = ""
    role: str = "USER"
    apiPassword: Optional[str] = None


@app.post("/api/users", status_code=201)
async def api_create_user(
    payload: UserCreateApiRequest,
    x_api_key: Optional[str] = Header(default=None, alias="X-API-Key"),
    db=Depends(get_db)
):
    """앱에서 사용자 생성을 위한 REST API (생성 암호 검증 필수)."""
    auth_err = verify_api_key(x_api_key, payload.apiPassword)
    if auth_err:
        return auth_err

    if not payload.loginId.strip() or not payload.password or not payload.memberName.strip():
        return JSONResponse(
            {"status": "error", "message": "loginId, password, memberName은 필수입니다."},
            status_code=400
        )

    new_member_no = await create_member_record(
        db,
        login_id=payload.loginId,
        password=payload.password,
        member_name=payload.memberName,
        phone=payload.phone,
        email=payload.email,
        member_mf=payload.memberMF,
        birth_date=payload.birthDate,
        birth_type=payload.birthType,
        address=payload.address,
        company_name=payload.companyName,
        job_title=payload.jobTitle,
        role=payload.role,
    )
    if new_member_no is None:
        return JSONResponse(
            {"status": "error", "message": "이미 사용 중인 아이디입니다."},
            status_code=409
        )

    await db.commit()
    return {
        "status": "success",
        "memberNo": new_member_no,
        "loginId": payload.loginId.strip(),
        "memberName": payload.memberName.strip(),
        "role": payload.role if payload.role in ("USER", "ADMIN") else "USER"
    }


class BoardCreateApiRequest(BaseModel):
    groupNo: int
    boardType: str = "NOTICE"
    title: str
    content: str = ""
    eventDate: str = ""
    eventLocation: str = ""
    authorNo: Optional[int] = None
    apiPassword: Optional[str] = None


@app.post("/api/boards", status_code=201)
async def api_create_board(
    payload: BoardCreateApiRequest,
    x_api_key: Optional[str] = Header(default=None, alias="X-API-Key"),
    db=Depends(get_db)
):
    """앱에서 모임 공지(NOTICE) 및 일정(EVENT)을 등록하기 위한 REST API."""
    auth_err = verify_api_key(x_api_key, payload.apiPassword)
    if auth_err:
        return auth_err

    b_type = payload.boardType.strip().upper()
    if b_type not in ("NOTICE", "EVENT"):
        return JSONResponse(
            {"status": "error", "message": "boardType은 NOTICE 또는 EVENT여야 합니다."},
            status_code=400
        )

    if not payload.title.strip():
        return JSONResponse(
            {"status": "error", "message": "제목(title)은 필수입니다."},
            status_code=400
        )

    g_chk = await db.execute(text("""
        SELECT groupNo FROM ydGroup
        WHERE groupNo = :groupNo AND COALESCE(attrib, '') NOT LIKE '%XXX%'
    """), {"groupNo": payload.groupNo})
    if not g_chk.fetchone():
        return JSONResponse(
            {"status": "error", "message": "존재하지 않는 모임입니다."},
            status_code=404
        )

    new_board_no = await create_board_record(
        db,
        group_no=payload.groupNo,
        board_type=b_type,
        title=payload.title,
        content=payload.content,
        event_date=payload.eventDate,
        event_location=payload.eventLocation,
        author_no=payload.authorNo,
    )
    await db.commit()
    return {
        "status": "success",
        "boardNo": new_board_no,
        "groupNo": payload.groupNo,
        "boardType": b_type,
        "title": payload.title.strip()
    }
