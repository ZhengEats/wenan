"""问安 FastAPI 入口：登录会话、成员管理、SSE 对话（红旗拦截）、托管前端。"""
import asyncio
import hashlib
import hmac
import json
import re
import httpx
import time
from datetime import datetime, timedelta

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import db, safety
from . import archive as arch
from .config import FRONTEND_DIR, LLM_ADAPTER, SECRET, SUWEN_PASSWORD
from .llm import get_adapter
from .workspace import extract_section, SUMMARY_SECTION
from .workspace import member_dir, read_profile, save_basic_info, append_profile_note, \
    correct_profile_note, add_visit_record, update_basic_field, rename_member, \
    migrate_profile_notes, BASIC_UPDATABLE, refresh_summary, patch_persona

app = FastAPI(title="问安")
adapter = get_adapter(LLM_ADAPTER)
SESSION_TTL = 30 * 86400


# ---------- 会话（HMAC 签名 cookie，无外部依赖；多用户，token 带 user id） ----------
def _sign(payload: str) -> str:
    return hmac.new(SECRET.encode(), f"suwen:{payload}".encode(), hashlib.sha256).hexdigest()


def make_token(user_id: int) -> str:
    exp = str(int(time.time()) + SESSION_TTL)
    return f"{user_id}.{exp}.{_sign(f'{user_id}:{exp}')}"


def resolve_user(token: str) -> dict | None:
    """解析会话 cookie → 用户行。兼容改多用户前签发的旧 token（视为 admin）。"""
    try:
        parts = token.split(".")
        if len(parts) == 3:
            uid, exp, sig = parts
            if int(exp) <= time.time() or not hmac.compare_digest(sig, _sign(f"{uid}:{exp}")):
                return None
            return db.get_user_by_id(int(uid))
        if len(parts) == 2:   # 旧格式 exp.sig（单用户时期）→ 沿用为 admin 会话
            exp, sig = parts
            if int(exp) > time.time() and hmac.compare_digest(sig, _sign(exp)):
                return db.get_user_by_username("admin")
    except Exception:
        pass
    return None


def require_login(request: Request) -> dict:
    user = resolve_user(request.cookies.get("suwen_session", ""))
    if not user:
        raise HTTPException(401, "未登录")
    return user


def require_admin(request: Request) -> dict:
    user = require_login(request)
    if not user["is_admin"]:
        raise HTTPException(403, "仅管理员可操作")
    return user


def _public_user(u: dict) -> dict:
    return {"id": u["id"], "username": u["username"], "name": u["name"],
            "is_admin": bool(u["is_admin"]),
            "password": u.get("init_password", ""),
            "created_at": u.get("created_at", 0)}


class LoginBody(BaseModel):
    username: str = "admin"
    password: str


@app.post("/api/login")
def login(body: LoginBody, response: Response):
    u = db.get_user_by_username(body.username.strip().lower())
    if not u or not db.verify_password(body.password, u["password_hash"]):
        raise HTTPException(401, "用户名或密码错误")
    response.set_cookie("suwen_session", make_token(u["id"]), max_age=SESSION_TTL,
                        httponly=True, samesite="lax")
    return {"ok": True, "user": _public_user(u)}


@app.post("/api/logout")
def logout(response: Response):
    response.delete_cookie("suwen_session")
    response.delete_cookie("suwen_orig")   # 管理员切换视角的副 cookie 一并清除，防残留滥用
    return {"ok": True}


@app.get("/api/me")
def me(request: Request):
    u = require_login(request)
    orig = resolve_user(request.cookies.get("suwen_orig", ""))
    return {"ok": True, "adapter": LLM_ADAPTER, "user": _public_user(u),
            "switched": bool(orig and orig["is_admin"])}


# ---------- 用户管理（仅管理员） ----------
_PW_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"


def _gen_password(n: int = 8) -> str:
    import secrets as _s
    return "".join(_s.choice(_PW_ALPHABET) for _ in range(n))


def _pinyin_username(name: str) -> str:
    """姓名 → 全拼用户名；重名自动加数字后缀"""
    from pypinyin import lazy_pinyin
    base = re.sub(r"[^a-z0-9]", "", "".join(lazy_pinyin(name)).lower()) or "user"
    uname, i = base, 1
    while db.get_user_by_username(uname):
        i += 1
        uname = f"{base}{i}"
    return uname


class NewUserBody(BaseModel):
    name: str


@app.get("/api/users")
def get_users(request: Request):
    require_admin(request)
    return [_public_user(u) for u in db.list_users()]


@app.post("/api/users")
def create_user(body: NewUserBody, request: Request):
    require_admin(request)
    name = body.name.strip()
    if not name:
        raise HTTPException(400, "请填写姓名")
    if len(name) > 20:
        raise HTTPException(400, "姓名太长")
    username = _pinyin_username(name)
    pw = _gen_password()
    u = db.add_user(username, name, pw)
    return _public_user(u)


@app.post("/api/users/{user_id}/reset_password")
def reset_user_password(user_id: int, request: Request):
    require_admin(request)
    u = db.get_user_by_id(user_id)
    if not u:
        raise HTTPException(404, "用户不存在")
    pw = _gen_password()
    db.set_user_password(user_id, pw)
    return {"ok": True, "password": pw}


@app.delete("/api/users/{user_id}")
def remove_user(user_id: int, request: Request):
    """删除用户：连同 TA 名下全部成员、对话、记录、健康档案与上传文件一起删除；管理员账号不可删"""
    require_admin(request)
    u = db.get_user_by_id(user_id)
    if not u:
        raise HTTPException(404, "用户不存在")
    if u["is_admin"]:
        raise HTTPException(400, "管理员账号不可删除")
    from .workspace import delete_member_dir
    for m in db.list_members(user_id):
        db.delete_member(m["id"])
        delete_member_dir(m["id"], m["name"])
    db.delete_user(user_id)
    return {"ok": True}


@app.post("/api/users/{user_id}/switch")
def switch_user(user_id: int, request: Request, response: Response):
    """管理员切换到该用户视角（查看/管理 TA 的成员与数据）；原管理员身份存副 cookie 以便切回"""
    admin = require_admin(request)
    if user_id == admin["id"]:
        raise HTTPException(400, "不能切换到自己")
    target = db.get_user_by_id(user_id)
    if not target:
        raise HTTPException(404, "用户不存在")
    response.set_cookie("suwen_session", make_token(target["id"]), max_age=SESSION_TTL,
                        httponly=True, samesite="lax")
    response.set_cookie("suwen_orig", make_token(admin["id"]), max_age=SESSION_TTL,
                        httponly=True, samesite="lax")
    return {"ok": True, "user": _public_user(target)}


@app.post("/api/users/back")
def switch_back(request: Request, response: Response):
    """从切换视角切回管理员。注意路由顺序：必须先于 /api/users/{user_id}/switch 匹配？不同方法路径不冲突"""
    u = resolve_user(request.cookies.get("suwen_orig", ""))
    if not u or not u["is_admin"]:
        raise HTTPException(403, "没有可返回的管理员身份")
    response.set_cookie("suwen_session", make_token(u["id"]), max_age=SESSION_TTL,
                        httponly=True, samesite="lax")
    response.delete_cookie("suwen_orig")
    return {"ok": True, "user": _public_user(u)}


# ---------- 成员 ----------
class MemberBody(BaseModel):
    name: str
    relation: str = "本人"
    birth: str = ""
    is_child: bool = False


@app.get("/api/members")
def get_members(request: Request):
    u = require_login(request)
    return db.list_members(u["id"])


@app.post("/api/members")
def create_member(body: MemberBody, request: Request):
    u = require_login(request)
    m = db.add_member(u["id"], body.name.strip(), body.relation, body.birth, body.is_child)
    member_dir(m["id"], m["name"], m["relation"])  # 建 workspace
    return m


@app.delete("/api/members/{member_id}")
def remove_member(member_id: int, request: Request):
    """删除成员：连同对话、记录、档案与全部上传文件一起删除；「本人」不可删"""
    u = require_login(request)
    m = db.get_member(member_id, u["id"])
    if not m:
        raise HTTPException(404, "成员不存在")
    if m.get("relation") == "本人":
        raise HTTPException(400, "「本人」不可删除")
    db.delete_member(member_id)
    from .workspace import delete_member_dir
    delete_member_dir(member_id, m["name"])
    return {"ok": True}


@app.get("/api/members/{member_id}/profile")
def get_profile(member_id: int, request: Request):
    u = require_login(request)
    m = db.get_member(member_id, u["id"])
    if not m:
        raise HTTPException(404, "成员不存在")
    try:
        migrate_profile_notes(member_id, m["name"])   # 旧要点结构迁移（幂等）
    except Exception as e:
        print("档案迁移失败（不影响查看）:", e)
    return {"member": m, "profile": read_profile(member_id, m["name"])}


class BasicBody(BaseModel):
    birth: str = ""
    sex: str = ""
    height: str = ""
    weight: str = ""
    blood: str = ""
    allergy: str = ""
    chronic: str = ""
    family: str = ""


@app.post("/api/members/{member_id}/basic")
def save_basic(member_id: int, body: BasicBody, request: Request):
    u = require_login(request)
    m = db.get_member(member_id, u["id"])
    if not m:
        raise HTTPException(404, "成员不存在")
    profile = save_basic_info(member_id, m["name"], body.model_dump())
    return {"ok": True, "profile": profile}


class BasicAIBody(BaseModel):
    text: str = ""


@app.post("/api/members/{member_id}/basic_ai")
async def save_basic_ai(member_id: int, body: BasicAIBody, request: Request):
    """引导式填写：用户自由描述，AI 抽取基本信息写入健康档案。"""
    u = require_login(request)
    m = db.get_member(member_id, u["id"])
    if not m:
        raise HTTPException(404, "成员不存在")
    if not body.text.strip():
        raise HTTPException(400, "请先填写描述")
    sysp = (
        "你是信息抽取器。从用户对家人基本情况的自然语言描述中抽取字段，"
        '只输出一个 JSON 对象，不要任何其他文字、不要代码块：'
        '{"birth":"","sex":"","height":"","weight":"","blood":"","allergy":"","chronic":"","family":""}。'
        "字段含义：birth 出生日期(如 1958-06-15，只知道年月就 1958-06，尽量精确到日)，sex 性别(男/女)，height 身高cm，weight 体重kg，"
        "blood 血型，allergy 过敏史(没有则写 无)，chronic 慢性病与长期用药，family 家族史。"
        "描述中没提到的字段留空字符串；数字不带单位。"
    )
    out = ""
    try:
        async for ch in adapter.complete(m["name"], sysp, [], body.text.strip()[:2000]):
            out += ch
    except Exception as e:
        raise HTTPException(502, f"AI 解析失败：{e}")
    mm = re.search(r"\{.*\}", out, re.S)
    try:
        raw = json.loads(mm.group(0)) if mm else {}
    except Exception:
        raise HTTPException(502, "AI 返回格式异常，请换个说法再试")
    data = {k: str(raw.get(k) or "").strip()[:200]
            for k in ("birth", "sex", "height", "weight", "blood", "allergy", "chronic", "family")}
    profile = save_basic_info(member_id, m["name"], data)
    return {"ok": True, "data": data, "profile": profile}


@app.get("/api/members/{member_id}/messages")
def get_msgs(member_id: int, request: Request):
    u = require_login(request)
    if not db.get_member(member_id, u["id"]):
        raise HTTPException(404, "成员不存在")
    return db.get_messages(member_id)


class DelMsgsBody(BaseModel):
    ids: list[int] = []


@app.post("/api/members/{member_id}/delete_messages")
def delete_msgs(member_id: int, body: DelMsgsBody, request: Request):
    u = require_login(request)
    m = db.get_member(member_id, u["id"])
    if not m:
        raise HTTPException(404, "成员不存在")
    return {"ok": True, "deleted": db.delete_messages(member_id, body.ids)}


# ---------- 归档批次（归档卡片撤销） ----------
@app.get("/api/members/{member_id}/archives")
def get_archives(member_id: int, request: Request):
    u = require_login(request)
    if not db.get_member(member_id, u["id"]):
        raise HTTPException(404, "成员不存在")
    return db.list_archives(member_id)


@app.post("/api/members/{member_id}/archives/{batch}/revoke")
def revoke_archive(member_id: int, batch: str, request: Request):
    """整批撤销：删 logs、删档案行、标记撤销、重算当前摘要"""
    u = require_login(request)
    m = db.get_member(member_id, u["id"])
    if not m:
        raise HTTPException(404, "成员不存在")
    ok, msg = arch.revoke_batch(member_id, m["name"], batch)
    if not ok:
        raise HTTPException(400, msg)
    return {"ok": True}


# ---------- 对话（SSE） ----------
class ChatBody(BaseModel):
    member_id: int
    message: str


# ---------- 文件上传 ----------
from fastapi import File, UploadFile  # noqa: E402
from pydantic import BaseModel as _BM  # noqa: E402


class ReportBody(_BM):
    fname: str  # 已上传文件名（上传接口返回的 name）


from .workspace import (list_uploads, save_upload, upload_dir,  # noqa: E402
                        list_all_files, extract_text, save_parsed,
                        read_parsed, delete_parsed, _find_file)


IMG_MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
            ".webp": "image/webp", ".gif": "image/gif"}


CLEAN_SYS = """你是健康资料整理助手。下面是从用户上传的医疗文件（体检报告/检验单/病历/处方等）里提取的原始文字，可能顺序错乱、夹杂页眉页脚、水印、页码、乱码。整理成干净易读的 Markdown：
- 开头固定三行摘要（## 摘要 小节）：
  检查项目：（一句话，如"血常规 + C反应蛋白"）
  关键异常值：（列出异常项和数值，带 ↑↓；没有异常写"未见异常"）
  结论：（一句话概括；没有明确结论写"报告未给出明确结论"）
- 检验/检查指标用表格：| 指标 | 结果 | 单位 | 参考区间 |，异常值在结果后标 ↑ 或 ↓
- 诊断、结论、建议、用药等各自成小节（## 小标题），条目化列出
- 去掉页眉页脚、水印、页码、系统乱码等无关内容
- 保留全部数值和关键信息，不要遗漏、不要编造图片/文字里没有的内容
- 看不清或缺失的内容标注（不清）
- 直接输出整理结果，不要任何开场白和解释"""


async def _clean_text_with_llm(raw: str) -> str:
    """把 pypdf/视觉出来的原始文字交给 AI 整理成结构化 Markdown"""
    from .llm import get_adapter
    from .config import LLM_ADAPTER
    ad = get_adapter(LLM_ADAPTER)
    if not hasattr(ad, "complete"):
        return raw
    out = ""
    async for chunk in ad.complete("整理", CLEAN_SYS, [], raw[:12000]):
        out += chunk
    return out.strip() or raw


async def _parse_to_md(member_id: int, m_name: str, fname: str) -> str:
    """完整解析链路：本地提取/视觉识别 → AI 整理 → 返回最终 Markdown"""
    f = _find_file(member_id, m_name, fname)
    is_image = bool(f and f.suffix.lower() in IMG_MIME)
    raw = await _file_text(member_id, m_name, fname)
    if not raw:
        return ""
    return raw if is_image else await _clean_text_with_llm(raw)


async def _parse_and_save(member_id: int, m_name: str, fname: str) -> str:
    """解析并写入 sidecar md；失败静默（不影响上传）"""
    try:
        md = await _parse_to_md(member_id, m_name, fname)
        if md:
            save_parsed(member_id, m_name, fname, md)
        return md
    except Exception as e:
        print("文件解析失败（不影响上传）:", e)
        return ""


async def _file_text(member_id: int, m_name: str, fname: str) -> str:
    """提取文件文字：本地能提的提（PDF/纯文本）；提不到且是图片 → 走视觉模型识别"""
    text = extract_text(member_id, m_name, fname)
    if text:
        return text
    f = _find_file(member_id, m_name, fname)
    if f and f.suffix.lower() in IMG_MIME:
        from .llm import vision_transcribe
        text = await vision_transcribe(f.read_bytes(), IMG_MIME[f.suffix.lower()])
    return text


async def _try_extract_and_save(member_id: int, m_name: str, fname: str) -> str:
    """上传后自动解析存 sidecar；失败不影响上传"""
    return await _parse_and_save(member_id, m_name, fname)


@app.post("/api/members/{member_id}/files")
async def upload_file(member_id: int, request: Request, file: UploadFile = File(...)):
    u = require_login(request)
    m = db.get_member(member_id, u["id"])
    if not m:
        raise HTTPException(404, "成员不存在")
    content = await file.read()
    if len(content) > 20 * 1024 * 1024:
        raise HTTPException(413, "文件超过 20MB")
    # 同名同大小的文件已上传过 → 不重复入库，直接返回已有记录
    for f in list_uploads(member_id, m["name"]):
        if f["orig"] == (file.filename or "file") and f["size"] == len(content):
            return {**f, "duplicate": True}
    info = save_upload(member_id, m["name"], file.filename or "file", content)
    # 立即返回，解析（视觉/提取 + AI 整理）在后台进行，完成后写入 sidecar md
    import asyncio as _aio
    _aio.create_task(_parse_and_save(member_id, m["name"], info["name"]))
    return info


@app.get("/api/members/{member_id}/files")
async def get_files(member_id: int, request: Request):
    u = require_login(request)
    m = db.get_member(member_id, u["id"])
    if not m:
        raise HTTPException(404, "成员不存在")
    files = list_all_files(member_id, m["name"])
    # 还没解析过的文件（历史文件/解析中断）：后台自动补解析
    import asyncio as _aio
    for f in files:
        if not f.get("text"):
            _aio.create_task(_parse_and_save(member_id, m["name"], f["name"]))
    return files


@app.get("/api/members/{member_id}/files/{fname}")
def get_file(member_id: int, fname: str, request: Request):
    u = require_login(request)
    m = db.get_member(member_id, u["id"])
    if not m:
        raise HTTPException(404, "成员不存在")
    f = upload_dir(member_id, m["name"]) / fname
    if not f.is_file():
        raise HTTPException(404, "文件不存在")
    return FileResponse(f)


@app.delete("/api/members/{member_id}/files/{fname}")
def delete_file(member_id: int, fname: str, request: Request):
    u = require_login(request)
    m = db.get_member(member_id, u["id"])
    if not m:
        raise HTTPException(404, "成员不存在")
    d = upload_dir(member_id, m["name"])
    f = (d / fname).resolve()
    if d.resolve() not in f.parents or not f.is_file():
        raise HTTPException(404, "文件不存在")
    f.unlink()
    delete_parsed(member_id, m["name"], fname)
    return {"ok": True}


# ---------- 文件解析（重新提取文字；PDF 同时抽检验指标入档案） ----------
@app.post("/api/members/{member_id}/files/parse")
async def parse_member_file(member_id: int, body: ReportBody, request: Request):
    u = require_login(request)
    m = db.get_member(member_id, u["id"])
    if not m:
        raise HTTPException(404, "成员不存在")
    f = _find_file(member_id, m["name"], body.fname)
    if not f:
        raise HTTPException(404, "文件不存在")
    text = await _parse_and_save(member_id, m["name"], body.fname)
    labs = None
    if f.suffix.lower() == ".pdf" and len(text) >= 30:
        labs = await _extract_labs_to_profile(member_id, m, text)
    return {"text": text, "labs": labs}


# ---------- 就诊报告（永久留存，带日期） ----------
from .workspace import list_reports, save_report, report_dir  # noqa: E402
from fastapi import Form  # noqa: E402


@app.post("/api/members/{member_id}/reports")
async def upload_report(member_id: int, request: Request,
                        file: UploadFile = File(...), date: str = Form(...)):
    u = require_login(request)
    m = db.get_member(member_id, u["id"])
    if not m:
        raise HTTPException(404, "成员不存在")
    import re
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", date):
        raise HTTPException(400, "日期格式应为 YYYY-MM-DD")
    content = await file.read()
    if len(content) > 20 * 1024 * 1024:
        raise HTTPException(413, "文件超过 20MB")
    return save_report(member_id, m["name"], date, file.filename or "file", content)


@app.get("/api/members/{member_id}/reports")
def get_reports(member_id: int, request: Request):
    u = require_login(request)
    m = db.get_member(member_id, u["id"])
    if not m:
        raise HTTPException(404, "成员不存在")
    return list_reports(member_id, m["name"])


@app.get("/api/members/{member_id}/reports/{fname}")
def get_report_file(member_id: int, fname: str, request: Request):
    u = require_login(request)
    m = db.get_member(member_id, u["id"])
    if not m:
        raise HTTPException(404, "成员不存在")
    f = report_dir(member_id, m["name"]) / fname
    if not f.is_file():
        raise HTTPException(404, "文件不存在")
    return FileResponse(f)


@app.delete("/api/members/{member_id}/reports/{fname}")
def delete_report(member_id: int, fname: str, request: Request):
    u = require_login(request)
    m = db.get_member(member_id, u["id"])
    if not m:
        raise HTTPException(404, "成员不存在")
    d = report_dir(member_id, m["name"])
    f = (d / fname).resolve()
    if d.resolve() not in f.parents or not f.is_file():
        raise HTTPException(404, "文件不存在")
    f.unlink()
    return {"ok": True}


# ---------- 体征打卡（M2） ----------
from pydantic import BaseModel  # noqa: E402


class LogBody(BaseModel):
    kind: str  # weight / bp
    value: float
    value2: float | None = None  # bp: 舒张压


@app.post("/api/members/{member_id}/logs")
def post_log(member_id: int, body: LogBody, request: Request):
    u = require_login(request)
    m = db.get_member(member_id, u["id"])
    if not m:
        raise HTTPException(404, "成员不存在")
    if body.kind not in ("weight", "bp"):
        raise HTTPException(400, "kind 仅支持 weight / bp")
    if body.kind == "bp" and (body.value2 is None or not (30 <= body.value <= 260 and 30 <= body.value2 <= 160)):
        raise HTTPException(400, "血压数值不在合理范围")
    if body.kind == "weight" and not (2 <= body.value <= 250):
        raise HTTPException(400, "体重数值不在合理范围")
    return db.add_log(member_id, body.kind,
                      {"value": body.value, "value2": body.value2})


@app.get("/api/members/{member_id}/logs")
def get_logs(member_id: int, request: Request, kind: str | None = None, days: int = 90):
    u = require_login(request)
    m = db.get_member(member_id, u["id"])
    if not m:
        raise HTTPException(404, "成员不存在")
    return db.list_logs(member_id, kind, days)


# ---------- 用药时间线与复查提醒（M2） ----------
class MedBody(BaseModel):
    action: str  # start / stop / dose
    drug: str
    dose: str = ""
    note: str = ""


class FollowBody(BaseModel):
    date: str  # YYYY-MM-DD
    items: str = ""
    done: bool = False
    advance: int = 0  # 提前提醒分钟数（复查日 08:00 起）


@app.post("/api/members/{member_id}/meds")
def post_med(member_id: int, body: MedBody, request: Request):
    u = require_login(request)
    m = db.get_member(member_id, u["id"])
    if not m:
        raise HTTPException(404, "成员不存在")
    if body.action not in ("start", "stop", "dose"):
        raise HTTPException(400, "action 仅支持 start / stop / dose")
    if not body.drug.strip():
        raise HTTPException(400, "药名不能为空")
    return db.add_log(member_id, "med", {
        "action": body.action, "drug": body.drug.strip(),
        "dose": body.dose.strip(), "note": body.note.strip()})


@app.post("/api/members/{member_id}/followups")
def post_followup(member_id: int, body: FollowBody, request: Request):
    u = require_login(request)
    m = db.get_member(member_id, u["id"])
    if not m:
        raise HTTPException(404, "成员不存在")
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", body.date):
        raise HTTPException(400, "日期格式应为 YYYY-MM-DD")
    advance = max(0, int(body.advance or 0))
    data = {"date": body.date, "items": body.items.strip(), "done": body.done,
            "advance": advance}
    # 复查为单次提醒：复查日 08:00（减提前量）；已过期则不提醒
    data["next_at"] = _next_at("", body.date, "08:00", advance)
    return db.add_log(member_id, "followup", data)


# ---------- 检查提醒：测量提醒（体重/血压/血糖）与用药提醒 ----------
MS_LABEL = {"weight": "体重", "bp": "血压", "sugar": "血糖"}


class RemindBody(BaseModel):
    rtype: str      # measure（测量提醒）/ med（用药提醒）
    target: str = ""  # measure: weight/bp/sugar；med: 药名
    freq: str = ""    # 每天 / 每周 / 每月 / 自由填写
    text: str = ""
    date: str = ""    # 起始日期 YYYY-MM-DD（默认今天）
    time: str = ""    # 提醒时刻 HH:MM（默认 08:00）
    advance: int = 0  # 提前提醒分钟数（0=准时）


def _norm_time(t: str, default: str = "08:00") -> str:
    t = (t or "").strip()
    if re.match(r"^\d{1,2}:\d{2}$", t):
        h, mi = map(int, t.split(":"))
        if 0 <= h < 24 and 0 <= mi < 60:
            return f"{h:02d}:{mi:02d}"
    return default


def _next_at(freq: str, date: str, tm: str, advance: int,
             after: datetime | None = None) -> str | None:
    """按频率从起始日期推算下一次提醒时刻（已减提前量），ISO 'YYYY-MM-DDTHH:MM'；
    频率未知 → 视为单次；'必要时' → 不提醒"""
    adv = timedelta(minutes=max(0, int(advance or 0)))
    try:
        occ = datetime.strptime(date, "%Y-%m-%d")
    except ValueError:
        occ = datetime.now()
    try:
        h, mi = map(int, tm.split(":"))
        occ = occ.replace(hour=h, minute=mi, second=0, microsecond=0)
    except (ValueError, AttributeError):
        occ = occ.replace(hour=8, minute=0, second=0, microsecond=0)
    now = after or datetime.now()
    freq = (freq or "").strip()
    if freq == "必要时":
        return None

    def step(o: datetime) -> datetime | None:
        if freq == "每周":
            return o + timedelta(days=7)
        if freq in ("每天", "每天一次"):
            return o + timedelta(days=1)
        if freq == "每天两次":
            return o + timedelta(hours=12)
        if freq == "每天三次":
            return o + timedelta(hours=8)
        if freq == "每月":
            ny, nm = (o.year + 1, 1) if o.month == 12 else (o.year, o.month + 1)
            try:
                return o.replace(year=ny, month=nm)
            except ValueError:  # 2/29 → 2/28
                return o.replace(year=ny, month=nm, day=28)
        return None  # 未知频率：单次

    for _ in range(3000):
        if occ - adv >= now:
            return (occ - adv).isoformat(timespec="minutes")
        nxt = step(occ)
        if nxt is None:
            return None
        occ = nxt
    return None


def _remind_with_schedule(data: dict) -> dict:
    """给提醒 data 补齐日期/时刻/提前量并算出 next_at（AI 抽取的提醒也走这里）"""
    d = dict(data)
    d.setdefault("date", datetime.now().strftime("%Y-%m-%d"))
    d["time"] = _norm_time(d.get("time", ""))
    d.setdefault("advance", 0)
    d["next_at"] = _next_at(d.get("freq", ""), d["date"], d["time"], d["advance"])
    return d


def _remind_text(data: dict) -> tuple[str, str]:
    """提醒的通知标题与正文"""
    if data.get("rtype") == "measure":
        title = f"该测{MS_LABEL.get(data.get('target'), data.get('target', ''))}了"
        freq = data.get("freq", "")
        body = f"{freq}{title}" + (f" · {data['text']}" if data.get("text") else "")
    else:
        title = f"该吃{data.get('target', '')}了"
        body = (data.get("freq", "") + " · " + title) + (f" · {data['text']}" if data.get("text") else "")
    return title, body


@app.post("/api/members/{member_id}/reminders")
def post_reminder(member_id: int, body: RemindBody, request: Request):
    u = require_login(request)
    m = db.get_member(member_id, u["id"])
    if not m:
        raise HTTPException(404, "成员不存在")
    if body.rtype not in ("measure", "med"):
        raise HTTPException(400, "rtype 仅支持 measure / med")
    if body.rtype == "measure" and body.target not in ("weight", "bp", "sugar"):
        raise HTTPException(400, "测量提醒 target 仅支持 weight / bp / sugar")
    if body.rtype == "med" and not body.target.strip():
        raise HTTPException(400, "药名不能为空")
    date = body.date.strip() or datetime.now().strftime("%Y-%m-%d")
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", date):
        raise HTTPException(400, "日期格式应为 YYYY-MM-DD")
    tm = _norm_time(body.time)
    data = _remind_with_schedule({
        "rtype": body.rtype, "target": body.target.strip(),
        "freq": body.freq.strip(), "text": body.text.strip(),
        "date": date, "time": tm, "advance": max(0, body.advance)})
    return db.add_log(member_id, "remind", data)


@app.delete("/api/members/{member_id}/reminders/{log_id}")
def delete_reminder(member_id: int, log_id: int, request: Request):
    u = require_login(request)
    if not db.get_member(member_id, u["id"]):
        raise HTTPException(404, "成员不存在")
    if not db.delete_log(member_id, log_id):
        raise HTTPException(404, "提醒不存在")
    return {"ok": True}


@app.get("/api/reminders/due")
def reminders_due(request: Request):
    """到点的提醒：取出并推进 next_at（每个周期只提醒一次）。
    旧数据没有 next_at 的，惰性补算，从现在起开始生效。"""
    u = require_login(request)
    now = datetime.now()
    items = []
    for m in db.list_members(u["id"]):
        name = m.get("relation") or m.get("name") or ""
        for l in db.list_logs(m["id"], kind="remind", days=36500):
            d = l["data"]
            if d.get("rtype") not in ("measure", "med"):
                continue
            na = d.get("next_at")
            if not na:
                # 旧提醒：补算排程，从现在开始生效
                d = _remind_with_schedule(d)
            try:
                t = datetime.fromisoformat(d["next_at"])
            except (KeyError, ValueError, TypeError):
                continue
            if t > now:
                continue
            fired_at = d["next_at"]
            d["next_at"] = _next_at(d.get("freq", ""), d.get("date", ""),
                                    d.get("time", "08:00"), d.get("advance", 0),
                                    after=now)
            db.update_log_data(l["id"], d)
            title, body = _remind_text(d)
            items.append({"member_id": m["id"], "member": name, "id": l["id"],
                          "title": title, "body": body, "notify_at": fired_at})
        for l in db.list_logs(m["id"], kind="followup", days=36500):
            d = l["data"]
            if d.get("done") or not d.get("next_at"):
                continue
            try:
                t = datetime.fromisoformat(d["next_at"])
            except (ValueError, TypeError):
                continue
            if t > now:
                continue
            fired_at = d["next_at"]
            d["next_at"] = None  # 复查单次，提醒过就不再推
            db.update_log_data(l["id"], d)
            items.append({"member_id": m["id"], "member": name, "id": l["id"],
                          "title": "复查提醒", "notify_at": fired_at,
                          "body": f"{d.get('date', '')} {d.get('items', '')}".strip()})
    return {"items": items}


# ---------- 体检报告 PDF 解析（M3） ----------
LAB_SYS = ("你是检验报告数据抽取器。从体检/检验报告文字中抽取检验指标，只输出 JSON，"
           '格式 {"date":"YYYY-MM-DD 或未知","items":[{"name":"指标名","value":"数值","unit":"单位",'
           '"ref":"参考区间","flag":"high/low/normal"}]}。'
           "name 用规范中文简称（如 甘油三酯、尿酸、谷丙转氨酶）；只抽检验数值类指标，不要抽结论性文字。")


async def _extract_labs_to_profile(member_id: int, m: dict, text: str) -> dict | None:
    """从报告文字抽检验指标写入档案/趋势；失败返回 None（不抛错）"""
    from .llm import get_adapter
    from .config import LLM_ADAPTER
    out = ""
    try:
        async for chunk in get_adapter(LLM_ADAPTER).complete(m["name"], LAB_SYS, [], text[:12000]):
            out += chunk
        import re as _re
        mm = _re.search(r"\{.*\}", out, _re.S)
        if not mm:
            return None
        parsed = json.loads(mm.group(0))
        items = [it for it in parsed.get("items", [])
                 if isinstance(it.get("value"), (int, float, str)) and str(it.get("value")).strip()]
        if not items:
            return None
        date = parsed.get("date") or "未知日期"
        from .workspace import save_lab_results
        save_lab_results(member_id, m["name"], date, items)
        db.add_log(member_id, "lab", {"date": date, "items": items})
        return {"date": date, "items": items, "count": len(items)}
    except Exception as e:
        print("检验指标抽取失败（不影响文件解析）:", e)
        return None


@app.post("/api/members/{member_id}/parse_report")
async def parse_report(member_id: int, body: ReportBody, request: Request):
    """旧接口：PDF 报告解析指标（兼容保留，前端已改用 /files/parse）"""
    u = require_login(request)
    m = db.get_member(member_id, u["id"])
    if not m:
        raise HTTPException(404, "成员不存在")
    f = _find_file(member_id, m["name"], body.fname)
    if not f:
        raise HTTPException(404, "文件不存在")
    if f.suffix.lower() != ".pdf":
        raise HTTPException(400, "目前仅支持 PDF 报告")
    text = extract_text(member_id, m["name"], body.fname)
    save_parsed(member_id, m["name"], body.fname, text)
    if len(text) < 30:
        raise HTTPException(422, "PDF 里提取不到文字（可能是扫描图片版），请把关键指标拍照发给问安")
    r = await _extract_labs_to_profile(member_id, m, text)
    if not r:
        raise HTTPException(422, "没有解析出指标")
    return r


# ---------- 对话自动记录：从对话中抽取体征/用药/复查/档案要点 ----------
REC_SYSTEM = """你是健康数据抽取器。从家庭健康对话中抽取结构化记录，只输出一个 JSON 对象，不要输出任何其他文字。
要抽取的内容（来自用户消息，必要时可参考问安的回复）：
1. 体征测量：
   - 体重：{"kind":"weight","label":"体重 70.5kg","data":{"value":70.5}}
     用户用"斤"说体重时换算成 kg（12斤 → 6），value 一律存 kg 数值。婴幼儿体重同样处理。
   - 血压：{"kind":"bp","label":"血压 135/85","data":{"value":135,"value2":85}}
   - 血糖：{"kind":"sugar","label":"血糖 6.8","data":{"value":6.8}}
2. 用药变化：{"kind":"med","label":"开始吃氨氯地平 5mg 每天一次","data":{"action":"start","drug":"氨氯地平","dose":"5mg 每天一次","note":""}}
   action 取 start（开始用药）/ dose（剂量调整）/ stop（停药）
3. 复查计划：{"kind":"followup","label":"3月15日复查肝功能","data":{"date":"YYYY-MM-DD","items":"复查项目","done":false}}
   用户没说日期时 date 给空字符串并加 "date_unknown":true（如 {"date":"","date_unknown":true,...}），绝不猜一个日子。
4. 提醒（用户希望你定期提醒他做某事，如测量提醒、用药提醒）：
   - 测量提醒：{"kind":"remind","label":"每周六称一次体重","data":{"rtype":"measure","target":"weight","freq":"每周","date":"2026-12-26","text":""}}
     target 取 weight（体重）/ bp（血压）/ sugar（血糖）；freq 取 每天 / 每周 / 每月
     date 必须给出：从今天往后数，第一个符合该频率的日子。今天是 {{TODAY}}（星期 {{WEEKDAY}}）。
     用户说"每周六"→ date 就是最近的周六；"每天"→ 就是今天；"每月15号"→ 最近的15号；没说具体日子→ 今天。
     具体日子（如周六、15号）写进 text 备忘，如"每周六早晨空腹"。
   - 用药提醒：{"kind":"remind","label":"提醒每天吃二甲双胍","data":{"rtype":"med","target":"二甲双胍","freq":"每天","date":"2026-12-25","text":""}}
5. 就诊事实（用户提到去过医院/诊所看病）：visits 里一条一诊，
   {"date":"YYYY-MM-DD","dept":"科室","diagnosis":"诊断/主诉（≤40字）","note":"处置要点（用药/检查/医嘱，≤40字，可空）"}。
6. 档案要点（新诊断、过敏、手术史、家族史新信息、疫苗等长期事实）：profile_notes 里一条一个对象：
   {"cat":"类别","text":"客观事实（≤40字）","date":"YYYY-MM-DD"}
   类别 cat 只能取：诊断 / 过敏 / 用药 / 手术住院 / 家族史 / 疫苗。
   不属于这六类的事实（喂养方式、生活习惯、体征数值等）不要归档——体征数值由 logs 抽取进记录页，生活习惯只在对话里参考。
   规则：
   - 只记用户陈述的客观事实；问安的建议、分析、推测一律不记。
   - 与旧信息矛盾时（剂量调整、诊断修正），不写进 profile_notes，改放 corrections：
     {"old":"旧条目中能唯一识别它的一段文字","cat":"类别","text":"新事实（≤30字）"}。
   - 同一事实不重复记（已在档案里的不要再输出）。
7. 基本信息变更（姓名、性别、出生日期、血型、身高、体重基线、过敏史、慢性病、家族史概要等档案"基本信息"栏的内容）
   注意：用户提到"最近称了体重 X"这类最新测量时，它同时是基本信息体重变更——体重数值既按第 1 条进 logs，也在 basic_updates 里输出 {"weight":"6 kg"}，档案基本信息体重保持最新测量值。
   不放 profile_notes，放 basic_updates：{"name":"新姓名","sex":"男","birth":"2026-10","blood":"O",...}。
   只放用户明确说过的字段，没说的不要编。用户以第三人称提到成员真实姓名（如"儿子叫郑明远"）时输出 {"name":"郑明远"}。
label 用简短中文概括这条记录。数字必须是数字，不是字符串。
重要：逐句扫描用户消息，用户提到的每一条测量值/用药/复查/就诊/档案信息都必须抽取，一条不漏。
profile_notes 每轮最多 5 条，挑最重要的。
用户只是闲聊、提问、讨论，没有新事实时，输出 {}。
输出格式：{"logs":[...],"profile_notes":[...],"corrections":[...],"basic_updates":{...},"visits":[...]}"""


async def extract_records(user_msg: str, answer: str) -> dict | None:
    """主智能体从这轮对话口述里出归档条目（只出条目，落库走 arch.commit_batch）"""
    if not hasattr(adapter, "complete"):
        return None
    now = datetime.now()
    wd = "一二三四五六日"[now.weekday()]
    sys = REC_SYSTEM.replace("{{TODAY}}", now.strftime("%Y-%m-%d")).replace("{{WEEKDAY}}", wd)
    prompt = f"[用户说]\n{user_msg}\n\n[问安回复]\n{answer[:2000]}"
    chunks = [c async for c in adapter.complete("抽取", sys, [], prompt)]
    text = "".join(chunks).strip()
    if not text:
        return None
    text = re.sub(r"^```(json)?|```$", "", text, flags=re.M).strip()
    i, j = text.find("{"), text.rfind("}")
    if i < 0 or j <= i:
        return None
    out = json.loads(text[i:j + 1])
    return out if isinstance(out, dict) else None


def build_files_context(member_id: int, name: str) -> str:
    """成员文件目录（只列清单不带正文），AI 需要时用 read_member_file 工具读全文"""
    try:
        files = list_all_files(member_id, name, text_limit=1)
    except Exception as e:
        print("文件目录构建失败:", e)
        return "（暂无）"
    if not files:
        return "（暂无）"
    import time as _t
    parts = ["以下是成员的全部文件目录。与当前问题相关时，用 read_member_file 工具读取全文；无关时忽略。"]
    for f in files:
        d = f.get("date") or (f.get("ts") and _t.strftime("%Y-%m-%d", _t.localtime(f["ts"]))) or ""
        tags = [d] if d else []
        tags.append("报告" if f.get("src") == "report" else "上传")
        if f["is_image"]:
            tags.append("图片")
        parts.append(f"- {f['orig']}（{'，'.join(tags)}）")
    return "\n".join(parts)


# ---------- 对话工具：读文件全文 / 联网搜索（Bing 国内可达） ----------

CHAT_TOOLS = [
    {"type": "function", "function": {
        "name": "read_member_file",
        "description": "读取成员上传文件/就诊报告的完整解析文字（目录里的文件）。只在文件与当前问题相关时调用。",
        "parameters": {"type": "object", "properties": {
            "name": {"type": "string", "description": "文件名，与文件目录中列出的完全一致"}},
            "required": ["name"]}}},
    {"type": "function", "function": {
        "name": "read_member_archive",
        "description": "读取成员健康档案全文（诊断史、手术住院史、家族史、疫苗接种、检验与就诊记录等完整内容）。上下文里只给了当前摘要，需要更早的细节时调用。",
        "parameters": {"type": "object", "properties": {}, "required": []}}},
    {"type": "function", "function": {
        "name": "web_search",
        "description": "联网搜索最新资料（医学指南、药品信息、疾病知识等）。当问题超出你的知识范围、涉及最新指南/剂量变动，或家人明确要求查证时调用。不要滥用：常识性医学问题直接回答。注意：搜索结果可能与关键词无关，此时请换一组更具体的关键词再试一次（最多重试 1 次）；若仍无效，直接基于自身知识回答，并注明「未能联网核实」。不要把无关结果当作答案来源。",
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string", "description": "搜索关键词，中英文均可，建议 2~6 个词"}},
            "required": ["query"]}}},
]

_BING_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")


def _strip_tags(s: str) -> str:
    import html as _html
    return _html.unescape(re.sub(r"<[^>]+>", "", s or "")).strip()


def _unbing(url: str) -> str:
    """Bing 跳转链接（/ck/a?...u=a1<base64>）解码回真实 URL"""
    import base64
    url = _strip_tags(url)
    if "bing.com/ck/a" in url:
        m = re.search(r"[?&]u=a1([^&]+)", url)
        if m:
            s = m.group(1)
            s += "=" * (-len(s) % 4)
            try:
                return base64.urlsafe_b64decode(s).decode("utf-8", "ignore")
            except Exception:
                pass
    return url


async def _bing_one(query: str, top: int, ensearch: str) -> list:
    import re as _re
    async with httpx.AsyncClient(timeout=15, headers={
            "User-Agent": _BING_UA, "Accept-Language": "zh-CN,zh;q=0.9"},
            follow_redirects=True) as c:
        params = {"q": query, "mkt": "zh-CN", "count": str(top + 2)}
        if ensearch:
            params["ensearch"] = ensearch
        r = await c.get("https://cn.bing.com/search", params=params)
    r.raise_for_status()
    blocks = _re.findall(r'<li class="b_algo"[^>]*>(.*?)</li>', r.text, _re.S)
    if not blocks:   # 页面结构变化时兜底：直接抓 h2 链接
        blocks = _re.split(r"(?=<h2)", r.text)
    items = []
    for b in blocks:
        t = _re.search(r'<h2[^>]*><a[^>]*href="([^"]+)"[^>]*>(.*?)</a></h2>', b, _re.S)
        if not t:
            continue
        url, title = _unbing(t.group(1)), _strip_tags(t.group(2))
        sn = _re.search(r"<p[^>]*>(.*?)</p>", b, _re.S)
        snippet = _strip_tags(sn.group(1))[:200] if sn else ""
        if url.startswith("http"):
            items.append((title, url, snippet))
        if len(items) >= top:
            break
    return items


async def _bocha_search(query: str, top: int) -> list:
    """博查 API（国内可达，结果质量稳定）。返回 [(title,url,snippet)]"""
    from .config import BOCHA_KEY
    async with httpx.AsyncClient(timeout=20) as c:
        r = await c.post("https://api.bocha.cn/v1/web-search",
                         headers={"Authorization": f"Bearer {BOCHA_KEY}",
                                  "Content-Type": "application/json"},
                         json={"query": query, "count": min(top + 2, 10),
                               "summary": True})
    if r.status_code != 200:
        raise RuntimeError(f"博查 {r.status_code}: {r.text[:150]}")
    pages = ((r.json().get("data") or {}).get("webPages") or {}).get("value") or []
    out = []
    for p in pages:
        t = _strip_tags(p.get("name") or "")
        u = p.get("url") or ""
        s = _strip_tags(p.get("summary") or p.get("snippet") or "")[:250]
        if t and u.startswith("http"):
            out.append((t, u, s))
    return out[:top]


async def _web_search(query: str, top: int = 6) -> str:
    """博查优先；未配 key 或调用失败回退 Bing 抓取（尽力而为）"""
    query = (query or "").strip()
    if not query:
        return "（搜索词为空）"
    from .config import BOCHA_KEY
    items, err = [], ""
    if BOCHA_KEY:
        try:
            items = await _bocha_search(query, top)
        except Exception as e:
            err = f"（博查搜索失败：{e}）"
    if not items:   # 回退：Bing 抓取（默认版+ensearch 版并行合并）
        import asyncio as _aio
        results = await _aio.gather(
            _bing_one(query, top, ""),
            _bing_one(query, top, "1"),
            return_exceptions=True)
        seen = set()
        for r in results:
            if isinstance(r, Exception):
                continue
            for t, u, s in r:
                key = re.sub(r"[^\w\u4e00-\u9fff]", "", t)[:24]
                if key and key not in seen:
                    seen.add(key)
                    items.append((t, u, s))
        items = items[:top]
    if not items:
        return (err + f"（搜索「{query}」没有拿到结果）") if err \
            else f"（搜索「{query}」没有拿到结果）"
    return "\n\n".join(f"{i+1}. {t}\n链接：{u}" + (f"\n摘要：{s}" if s else "")
                       for i, (t, u, s) in enumerate(items))


async def _chat_tool_exec(member_id: int, m_name: str, tool: str, args: dict) -> str:
    if tool == "read_member_file":
        fn = (args.get("name") or "").strip()
        if not fn or "/" in fn or "\\" in fn or ".." in fn:
            return "（文件名无效）"
        # 显示名 → 存储名（存储名带时间戳前缀）
        stored = fn
        try:
            for f in list_all_files(member_id, m_name, text_limit=0):
                if fn in (f["orig"], f["name"]):
                    stored = f["name"]
                    break
        except Exception:
            pass
        text = read_parsed(member_id, m_name, stored)
        if not text:
            text = await _file_text(member_id, m_name, stored)
        return (text or "（该文件没有解析文字，可能还在解析中）")
    if tool == "read_member_archive":
        return read_profile(member_id, m_name)
    if tool == "web_search":
        return await _web_search(args.get("query", ""))
    return f"（未知工具：{tool}）"


@app.post("/api/chat")
async def chat(body: ChatBody, request: Request):
    u = require_login(request)
    m = db.get_member(body.member_id, u["id"])
    if not m:
        raise HTTPException(404, "成员不存在")
    msg = body.message.strip()
    if not msg:
        raise HTTPException(400, "空消息")

    # 附件：消息尾部的〔已附文件：…〕（前端上传后追加）→ 本轮同步解析，先解析后回答
    matt = re.search(r"〔已附文件：(.*?)〕", msg)
    att = [a.strip() for a in matt.group(1).split("、") if a.strip()] if matt else []
    user_text = re.sub(r"〔已附文件：.*?〕\n?", "", msg).strip() or "（见附件）"

    flag = safety.check(msg)
    user_msg_id = db.add_message(m["id"], "user", msg, red_flag=bool(flag))

    wdir = member_dir(m["id"], m["name"], m["relation"])
    now = datetime.now()
    wd = "一二三四五六日"[now.weekday()]
    pf = wdir / "人格.md"
    if not pf.exists():                       # 兼容旧目录：CLAUDE.md → 人格.md
        old = wdir / "CLAUDE.md"
        if old.exists():
            old.rename(pf)
    system_prompt = pf.read_text(encoding="utf-8") + f"""

【当前时间】{now.strftime('%Y-%m-%d')}（{wd}）{now.strftime('%H:%M')}。涉及"今天/最近/下周"等相对时间时以这个日期为准；写进档案或记录的日期用 YYYY-MM-DD。

【回答排版要求】（前端会渲染 Markdown，务必遵守）
- 短段落，每段 1~3 句，段落间空一行；不要大段文字糊在一起。
- 用「## 小标题」分节（如：可能的原因 / 建议 / 需要注意），每节条目控制在 3~5 条。
- 关键结论、数字（剂量/血压/体重等）用 **加粗** 突出。
- 列表用「- 」或「1. 」，一项一行，不要嵌套列表。
- 数据对比（如不同方案、用药时间表、指标区间）适合用 Markdown 表格「| a | b |」呈现，前端支持渲染。
- 开头先用一两句话直接给结论/核心建议，再展开细节。"""
    # 档案注入自适应：小档案全文全量（模型看到完整的人），大档案只带「当前摘要」节，
    # 全文细节用 read_member_archive 工具按需读（工具已常驻 CHAT_TOOLS）
    profile_full = read_profile(m["id"], m["name"])
    if len(profile_full) > 1500:
        profile = ("## 当前摘要\n" + (extract_section(profile_full, SUMMARY_SECTION) or "（暂无）")
                   + "\n\n（以上是当前摘要；诊断史/手术住院史/家族史/检验明细等完整内容"
                     "用 read_member_archive 工具按需读取）")
    else:
        profile = profile_full
    files_ctx = build_files_context(m["id"], m["name"])
    history = [
        {"role": h["role"], "content": h["content"]}
        for h in db.get_messages(m["id"], limit=40)
        if h["role"] in ("user", "assistant")
    ][:-1]

    async def gen():
        def sse(event: str, data: dict) -> str:
            return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"

        if flag:
            card = safety.RED_FLAG_CARD.format(
                matched=flag["matched"], deadline=flag["deadline"],
                department=flag["department"])
            yield sse("red_flag", {"text": card,
                                   "department": flag["department"],
                                   "deadline": flag["deadline"]})
        if safety.is_child_related(msg):
            yield sse("notice", {"text": "涉及婴幼儿，问安已切换为加倍谨慎模式（剂量按体重核算）。"})

        # ── 同步解析流水线：附件 → 子智能体条目化 → commit_batch 落库 → 结果带进本轮回答 ──
        parsed_ctx = ""
        if att:
            yield sse("notice", {"text": f"正在解析 {('、'.join(att))}…"})
            parsed_parts = []
            for orig in att:
                try:
                    stored = orig
                    for f in list_all_files(m["id"], m["name"], text_limit=0):
                        if orig in (f["orig"], f["name"]):
                            stored = f["name"]
                            break
                    md = read_parsed(m["id"], m["name"], stored)
                    if not md:
                        md = await _file_text(m["id"], m["name"], stored)
                    if not md:
                        raise ValueError("提取不到文字（可能是扫描图片版或仍在解析）")
                    rec = await arch.extract_items(m["name"], user_text, md)
                    if rec.get("worth") is False:
                        yield sse("notice", {"text": (rec.get("reason") or "该内容无需归档，问安只做了阅读。")})
                    else:
                        r = arch.commit_batch(m["id"], m["name"], rec,
                                              source=orig, user_id=u["id"])
                        if r["count"]:
                            yield sse("archive", {"batch": r["batch"], "source": orig,
                                                  "summary": r["summary"],
                                                  "applied": r["applied"]})
                    parsed_parts.append(f"### {orig}\n{md[:1200]}")
                except Exception as e:
                    print("同步解析失败:", e)
                    yield sse("notice", {"text": f"「{orig}」解析失败：{e}。问安先基于现有信息回答，"
                                                 f"可稍后在文件记录页重试解析。"})
            if parsed_parts:
                parsed_ctx = "\n\n[本次上传解析结果]\n" + "\n".join(parsed_parts) \
                    + "\n（本轮回答必须以这份解析结果为主要依据）"

        full = []
        q: asyncio.Queue = asyncio.Queue()

        async def executor(tool: str, args: dict) -> str:
            await q.put(sse("tool", {"name": tool,
                                     "arg": args.get("query") or args.get("name") or ""}))
            result = await _chat_tool_exec(m["id"], m["name"], tool, args)
            await q.put(sse("tool_done", {"name": tool}))
            return result

        async def run_stream():
            try:
                prompt = (f"[当前成员：{m['name']}（{m['relation']}）]\n[健康档案]\n{profile}"
                          f"\n\n[文件目录]\n{files_ctx}{parsed_ctx}\n\n[用户提问]\n{user_text}")
                async for delta in adapter.stream(m["name"], system_prompt, history, prompt,
                                                  tools=CHAT_TOOLS, executor=executor):
                    full.append(delta)
                    await q.put(sse("delta", {"text": delta}))
            except Exception as e:
                await q.put(sse("error", {"text": f"LLM 调用失败：{e}"}))
            await q.put("__END__")

        task = asyncio.create_task(run_stream())
        failed = False
        while True:
            item = await q.get()
            if item == "__END__":
                break
            yield item
            if item.startswith("event: error"):
                failed = True
        if failed:
            return
        answer = "".join(full)
        if flag:
            answer = safety.RED_FLAG_CARD.format(**flag) + "\n\n" + answer
        aid = db.add_message(m["id"], "assistant", answer, red_flag=bool(flag))
        try:
            migrate_profile_notes(m["id"], m["name"])   # 旧「对话记录要点」迁移进固定栏目（幂等）
            rec = await extract_records(user_text, answer)
            if rec:
                for it in rec.get("logs") or []:
                    if isinstance(it, dict) and it.get("kind") == "remind" \
                            and isinstance(it.get("data"), dict):
                        it["data"] = _remind_with_schedule(it["data"])
                cur_name = db.get_member(m["id"], u["id"])["name"]   # 改名后用新名归档
                r = arch.commit_batch(m["id"], cur_name, rec, source="对话", user_id=u["id"])
                if r["count"]:
                    yield sse("archive", {"batch": r["batch"], "source": "对话",
                                          "summary": r["summary"], "applied": r["applied"]})
        except Exception as e:
            print("自动记录失败（不影响对话）:", e)
        yield sse("done", {"ids": [user_msg_id, aid]})

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache",
                                      "X-Accel-Buffering": "no"})


@app.on_event("startup")
def startup():
    db.init_db(SUWEN_PASSWORD)
    # 存量成员：档案迁移 + 当前摘要首刷（模板拼装，幂等）
    for u in db.list_users():
        for mm in db.list_members(u["id"]):
            try:
                migrate_profile_notes(mm["id"], mm["name"])
                patch_persona(mm["id"], mm["name"])   # 存量人格补丁：全自动归档表述（幂等）
                refresh_summary(mm["id"], mm["name"])
            except Exception as e:
                print(f"startup 摘要刷新失败（{mm['name']}）:", e)


# ---------- 前端静态托管 ----------
_assets = FRONTEND_DIR / "assets"
if _assets.exists():
    app.mount("/assets", StaticFiles(directory=_assets), name="assets")

@app.get("/")
def index():
    f = FRONTEND_DIR / "index.html"
    if f.exists():
        # PWA 入口：禁止缓存，保证家人每次打开都是最新版
        return FileResponse(f, headers={"Cache-Control": "no-cache"})
    return {"status": "问安后端运行中（前端未构建）"}


@app.get("/manifest.webmanifest")
def manifest():
    f = FRONTEND_DIR / "manifest.webmanifest"
    if f.exists():
        return FileResponse(f, media_type="application/manifest+json",
                            headers={"Cache-Control": "no-cache"})
    raise HTTPException(404)


# Service Worker：提醒到点后发系统通知栏通知（Android 上必须经 SW 才能发通知）
@app.get("/sw.js")
def service_worker():
    f = FRONTEND_DIR / "sw.js"
    if f.exists():
        return FileResponse(f, media_type="application/javascript",
                            headers={"Cache-Control": "no-cache"})
    raise HTTPException(404)


# PWA 图标（可长期缓存，文件名不变内容基本不变）
@app.get("/icon-192.png")
def icon192():
    return FileResponse(FRONTEND_DIR / "icon-192.png", media_type="image/png")


@app.get("/icon-512.png")
def icon512():
    return FileResponse(FRONTEND_DIR / "icon-512.png", media_type="image/png")


@app.get("/apple-touch-icon.png")
def apple_icon():
    return FileResponse(FRONTEND_DIR / "apple-touch-icon.png", media_type="image/png")


_APK = FRONTEND_DIR / "问安.apk"


@app.get("/download/wenan.apk")
def download_apk():
    """安卓壳 App 下载（二维码/浏览器直接打开安装）"""
    if _APK.exists():
        return FileResponse(_APK, media_type="application/vnd.android.package-archive",
                            filename="wenan.apk",
                            headers={"Cache-Control": "no-cache"})
    raise HTTPException(404, "APK 未上传")


# 安卓壳最新版本（发新版时同步改这里 + AndroidManifest versionCode/versionName）
_APP_LATEST = {
    "versionCode": 13,
    "versionName": "2.2",
    "notes": "文件记录里打开 PDF 等文件后，返回手势可回到文件记录页；返回手势兜底优化。",
    "history": [
        {"v": "2.2", "note": "文件记录打开文件不再跳走；返回手势兜底回退"},
        {"v": "2.1", "note": "返回手势优化（浮层→对话→退出）；修复看图返回滚动跳底"},
        {"v": "2.0", "note": "在线更新最终验证版"},
        {"v": "1.9", "note": "下载完成自动弹安装窗（改用轮询，兼容所有机型）"},
        {"v": "1.8", "note": "在线更新流程验证版"},
        {"v": "1.7", "note": "修复应用内更新点击闪退"},
        {"v": "1.6", "note": "在线更新体验验证版"},
        {"v": "1.5", "note": "应用内在线更新；状态栏配色与界面统一"},
        {"v": "1.4", "note": "状态栏（时间/信号/电量）颜色与界面统一"},
        {"v": "1.3", "note": "更新机制上线；修复打开闪退"},
        {"v": "1.2", "note": "修复打开闪退"},
    ],
}


@app.get("/api/app/latest")
def app_latest():
    """壳版本检查：前端比对 UA 里的 WenAnApp/<versionCode> 决定是否弹更新横幅"""
    info = dict(_APP_LATEST)
    info["url"] = "/download/wenan.apk" if _APK.exists() else None
    return info
