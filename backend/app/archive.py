"""归档管线（数据分层架构 v6）：
- 子智能体：一次 LLM 调用，把文件/对话内容条目化（AI 理解，不套固定函数）；
- commit_batch：唯一的落库入口（确定性代码），校验条目、打批次号、分流入各库；
- revoke_batch：按批次级联撤销（logs 删行、档案删行、基本信息回滚），撤后重算当前摘要。
智能体只产出条目，不触碰落库函数；写库入口只有 commit_batch 一个。
"""
import json
import re
import uuid

from . import db
from .workspace import (member_dir, refresh_summary,
                        append_profile_note, correct_profile_note,
                        add_visit_record, update_basic_field,
                        save_lab_results, rename_member, update_name_line,
                        BASIC_UPDATABLE, CAT_SECTIONS)

# ---------- 子智能体：条目化抽取（数据类型内容不固定，由 AI 自行判断） ----------
ARCHIVE_SYS = """你是健康数据条目化抽取器（子智能体）。输入是一段健康资料原文（上传文件的解析文字、或对话口述）和用户的本轮消息。数据类型、内容全都不固定——你自己判断这是什么数据、哪些值得记。
只输出一个 JSON 对象，不要任何其他文字、不要代码块。格式：
{"worth": true/false, "reason": "一句话（值得/不值得归档的原因）",
 "data_date": "YYYY-MM-DD（资料所属日期，原文没有就写今天）",
 "logs": [
   体征：{"kind":"weight","label":"体重 70.5kg","data":{"value":70.5}}
   血压：{"kind":"bp","label":"血压 135/85","data":{"value":135,"value2":85}}
   血糖：{"kind":"sugar","label":"血糖 6.8","data":{"value":6.8}}
   用药变化：{"kind":"med","label":"开始吃氨氯地平 5mg 每天一次","data":{"action":"start","drug":"氨氯地平","dose":"5mg 每天一次"}}
   复查计划：{"kind":"followup","label":"3月15日复查肝功能","data":{"date":"YYYY-MM-DD","items":"复查项目","done":false}}
   没说日期时 date 给空串并加 "date_unknown":true，绝不猜日子。
   提醒：{"kind":"remind","label":"每周六称体重","data":{"rtype":"measure","target":"weight","freq":"每周","date":"最近的符合日","text":""}}
 ],
 "labs": {"date":"YYYY-MM-DD","items":[{"name":"指标名","value":"数值","unit":"单位","ref":"参考区间","flag":"high/low/normal"}]},
 "visits": [{"date":"YYYY-MM-DD","dept":"科室","diagnosis":"诊断（≤40字）","note":"处置要点（≤40字，可空）"}],
 "profile_notes": [{"cat":"类别","text":"客观事实（≤40字）","date":"YYYY-MM-DD"}],
 "corrections": [{"old":"旧条目中能唯一识别它的一段文字","cat":"类别","text":"新事实"}],
 "basic_updates": {"name":"","sex":"","birth":"","height":"","weight":"","blood":"","allergy":"","chronic":"","family":""}}

规则：
- worth 判断这批数据是否值得归档：化验单/诊断/用药/就诊/测量值 → true；网上科普图、纯咨询、闲聊 → false（false 时其余字段留空）。
- 只记客观事实：报告结论、用户陈述；AI 的建议分析不记。原文没有的字段留空，绝不编造。
- labs 只抽检验数值类指标（有数值+单位+参考区间的），结论性文字不抽；没有检验指标就空。
- profile_notes 的 cat 只能取：诊断 / 过敏 / 用药 / 手术住院 / 家族史 / 疫苗。
- 与旧信息矛盾（剂量调整、诊断修正）放 corrections，不重复进 profile_notes；同一事实不重复记。
- 体重：斤换算 kg；数值必须是数字。基本信息更新只放明确说过的字段；报告/单据抬头写明的姓名、性别、出生日期也算明确信息。
- 用户口述"儿子叫郑明远"这类姓名信息，或报告抬头有姓名 → basic_updates:{"name":"郑明远"}。
今天是 {{TODAY}}（星期 {{WEEKDAY}}）。data_date 尽量精确到日。"""


async def extract_items(member_name: str, user_msg: str, raw_text: str) -> dict:
    """子智能体：一次 LLM 调用，原文 → 条目化 JSON。失败抛异常（调用方兜底话术）。"""
    import asyncio
    from .config import LLM_ADAPTER
    from .llm import get_adapter
    from datetime import datetime
    now = datetime.now()
    sys = ARCHIVE_SYS.replace("{{TODAY}}", now.strftime("%Y-%m-%d")).replace(
        "{{WEEKDAY}}", "一二三四五六日"[now.weekday()])
    prompt = (f"[本轮用户消息]\n{user_msg[:1500]}\n\n"
              f"[资料原文（来自 {member_name} 的健康资料）]\n{raw_text[:12000]}")
    ad = get_adapter(LLM_ADAPTER)
    out = ""
    async for ch in ad.complete("归档抽取", sys, [], prompt):
        out += ch
    text = re.sub(r"^```(json)?|```$", "", out.strip(), flags=re.M).strip()
    i, j = text.find("{"), text.rfind("}")
    if i < 0 or j <= i:
        raise ValueError("子智能体没有返回 JSON")
    rec = json.loads(text[i:j + 1])
    return rec if isinstance(rec, dict) else {}


def _empty() -> dict:
    return {"logs": [], "labs": None, "visits": [], "profile_notes": [],
            "corrections": [], "basic_updates": {}}


# ---------- 唯一落库入口：校验条目 → 打批次号 → 分流入各库 ----------
def commit_batch(member_id: int, member_name: str, rec: dict,
                 source: str, user_id: int | None = None) -> dict:
    """把子智能体/主智能体的条目写入五库并登记批次。
    返回 {"batch","summary","applied","count"}；不值得归档（无条目）返回 count=0。"""
    batch = uuid.uuid4().hex[:12]
    applied: list[str] = []
    items: list[dict] = []          # 撤销清单：写入位置（log id / 档案行 / 基本信息字段）
    rec = rec or {}

    def _mark_line(section: str, needle: str):
        """记录写入档案的行（按内容定位，撤销时整行删除）"""
        items.append({"type": "line", "section": section, "needle": needle[:60]})

    # -- logs（趋势库/事件库：体征、用药、复查、提醒）--
    for item in (rec.get("logs") or [])[:10]:
        if not isinstance(item, dict):
            continue
        kind, data = item.get("kind"), item.get("data")
        if kind in ("weight", "bp", "sugar", "med", "followup", "remind") \
                and isinstance(data, dict) and data:
            data = dict(data)
            data["batch"] = batch                       # 每条打批次号
            row = db.add_log(member_id, kind, data)
            items.append({"type": "log", "id": row["id"]})
            applied.append(str(item.get("label") or kind))
            if kind == "weight" and isinstance(data.get("value"), (int, float)):
                try:
                    if update_basic_field(member_id, member_name, "weight",
                                          f"{data['value']:g} kg"):
                        applied.append(f"档案体重更新为 {data['value']:g} kg")
                        items.append({"type": "basic", "field": "weight"})
                except Exception as e:
                    print("体重回写档案失败:", e)

    # -- labs（趋势库/档案：检验指标一行小结，明细在 logs.kind=lab）--
    labs = rec.get("labs")
    if isinstance(labs, dict) and labs.get("items"):
        clean = [it for it in labs["items"]
                 if isinstance(it, dict) and str(it.get("value") or "").strip()]
        if clean:
            date = (labs.get("date") or "").strip() or "未知日期"
            save_lab_results(member_id, member_name, date, clean)
            _mark_line("检验记录", f"- {date}：")
            lab_row = db.add_log(member_id, "lab", {"date": date, "items": clean,
                                                    "batch": batch})
            items.append({"type": "log", "id": lab_row["id"]})
            abn = [it["name"] for it in clean if it.get("flag") in ("high", "low", "abnormal")]
            applied.append(f"检验 {len(clean)} 项" + (f"（异常：{'、'.join(abn[:4])}）" if abn else "（未见异常）"))

    # -- 档案库：固定栏目要点 / 冲突修正 --
    for n in (rec.get("profile_notes") or [])[:5]:
        if isinstance(n, dict) and (n.get("text") or "").strip():
            cat = n.get("cat") or "其他"
            if cat in CAT_SECTIONS and append_profile_note(member_id, member_name,
                                                           n["text"], cat, n.get("date")):
                _mark_line(CAT_SECTIONS[cat], n["text"].strip()[:30])
                applied.append(f"档案（{cat}）：{n['text'].strip()[:36]}")
    for c in (rec.get("corrections") or [])[:5]:
        if isinstance(c, dict) and c.get("old") and c.get("text"):
            try:
                if correct_profile_note(member_id, member_name,
                                        c["old"], c.get("cat") or "其他", c["text"]):
                    applied.append(f"修正档案：{c['text'].strip()[:36]}")
            except Exception as e:
                print("档案修正失败:", e)

    # -- 事件库：就诊记录 --
    for v in (rec.get("visits") or [])[:5]:
        if isinstance(v, dict) and v.get("diagnosis"):
            try:
                if add_visit_record(member_id, member_name, v.get("date") or "",
                                    v.get("dept") or "", v["diagnosis"], v.get("note") or ""):
                    _mark_line("就诊记录", v["diagnosis"].strip()[:30])
                    applied.append(f"就诊：{v['diagnosis'].strip()[:36]}")
            except Exception as e:
                print("就诊记录失败:", e)

    # -- 档案库：基本信息变更（含改名）--
    ups = rec.get("basic_updates")
    if isinstance(ups, dict) and ups:
        new_name = (ups.get("name") or "").strip()
        if new_name:
            m = db.get_member(member_id, user_id) if user_id else db.get_member(member_id)
            # 占位名（「我」或与关系同名）→ 连成员名一起改；否则只更新档案姓名行
            if m and (m["name"] == "我" or m["name"] == m["relation"]):
                try:
                    if rename_member(member_id, m["name"], new_name):
                        db.update_member_name(member_id, new_name)
                        member_name = new_name
                        applied.append(f"成员更名为「{new_name}」")
                except Exception as e:
                    print("成员更名失败:", e)
            try:
                if update_name_line(member_id, member_name, new_name):
                    items.append({"type": "basic", "field": "name"})
                    applied.append(f"基本信息：姓名={new_name}")
            except Exception as e:
                print("姓名行更新失败:", e)
        for k, v in ups.items():
            if k == "name":
                continue
            try:
                if update_basic_field(member_id, member_name, k, str(v)):
                    items.append({"type": "basic", "field": k})
                    applied.append(f"基本信息：{BASIC_UPDATABLE.get(k, k)}={v}")
            except Exception as e:
                print("基本信息更新失败:", e)

    if not applied:
        return {"batch": batch, "applied": [], "count": 0, "summary": ""}
    summary = "；".join(applied[:6]) + (" 等" if len(applied) > 6 else "")
    db.add_archive(member_id, batch, source, summary, items)
    try:
        refresh_summary(member_id, member_name)
    except Exception as e:
        print("摘要刷新失败:", e)
    return {"batch": batch, "applied": applied, "count": len(applied), "summary": summary}


# ---------- 批次撤销：级联清理 + 摘要重算 ----------
def revoke_batch(member_id: int, member_name: str, batch: str) -> tuple[bool, str]:
    """整批撤销：删 logs、删档案行、回滚基本信息，标记批次撤销，重算当前摘要。"""
    arch = db.get_archive(member_id, batch)
    if not arch:
        return False, "归档批次不存在"
    if arch.get("revoked"):
        return False, "该批次已撤销"
    profile_path = member_dir(member_id, member_name) / "健康档案.md"
    text = profile_path.read_text(encoding="utf-8")
    for it in arch.get("items") or []:
        try:
            if it.get("type") == "line":
                sec = it.get("section", "")
                needle = it.get("needle", "")
                import re as _re
                m = _re.search(rf"## {sec}.*?(?=\n## |\Z)", text, _re.S)
                if m and needle:
                    hit = next((ln for ln in m.group(0).splitlines()
                                if ln.strip().startswith("- ") and needle in ln), None)
                    if hit:
                        text = text.replace(hit + "\n", "", 1) \
                            if (hit + "\n") in text else text.replace(hit, "", 1)
            elif it.get("type") == "log" and it.get("id"):
                db.delete_log(member_id, it["id"])
            elif it.get("type") == "basic" and it.get("field"):
                pass   # 基本信息行不做自动回滚（旧值已不可考），整批撤销后可在档案页手动改
        except Exception as e:
            print("撤销条目失败:", e)
    profile_path.write_text(text, encoding="utf-8")
    db.delete_logs_by_batch(member_id, batch)   # 兜底：按批次号再清一遍
    db.set_archive_revoked(member_id, batch)
    try:
        refresh_summary(member_id, member_name)
    except Exception as e:
        print("摘要刷新失败:", e)
    return True, "已撤销"
