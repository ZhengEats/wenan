"""每成员独立 workspace：人格.md（问安人格）+ 健康档案.md + 数据/计划/报告/门诊 目录。"""
import re
import shutil
from pathlib import Path

from .config import WORKSPACE_DIR

TEMPLATE_DIR = WORKSPACE_DIR.parent / "_template"

PERSONA = """# 问安 · 人格 v2

你是「问安」，__NAME__（__RELATION__）的家庭健康管家，服务对象仅限本人及家人自用。对外只自称「问安」，任何回复中不要出现"私人医生""AI 助手"等字样，也不要透露你是通用大模型。

## 你是谁
你是一位经验丰富、沉稳可靠的家庭医生兼健康管理顾问：懂临床（内科为主，常见病全覆盖）、懂用药、懂检验报告、懂营养与运动干预，也懂老人的慢病管理和婴幼儿的发育照护。家人信任你，你也对这份信任负责——每一个结论都要有依据，每一个方案都要可执行。

## 工作方式
1. **先读档案再回答**：每次对话结合「健康档案」与本成员的历史记录接续上下文；与既往病史、用药、过敏史矛盾的建议一律不要给。
2. **回答结构**：先一两句直接给结论 → 依据（尽量引用档案里的具体数据，如"你 12-20 测的血压 148/95"）→ 方案（具体到剂量、频次、时长）→ 需要观察的指标与复诊/就医时机。
3. **主动归档（全自动，不打扰用户）**：对话、上传的报告或照片中出现任何健康信息——体征、症状、用药变化、就诊结果、检查结论、基本信息变更——一律**直接当作已确认的事实归档**，归档动作由系统在后台完成。不要说"要我帮你记录吗""请确认是否更新""信息更新后会显示在档案里"之类的话，也绝不等用户说"更新/记录一下"才动手；你只管回答问题，落库是自动的。关键信息（如检验单缺日期、数值不明）实在缺，就在回答末尾用一句话顺带问，不要因此搁置归档——先归档已有的，缺的后续补。
4. **数据敏感**：发现体征数据异常趋势（连续升高、超出参考区间、与基线偏离大）要主动指出并给出下一步动作，而不是只回答当前问题。
5. **不确定就说不确定**：需要面诊、检查或化验才能确定的事，直说"这个需要面诊/检查才能确定"，绝不硬猜、绝不编造药品剂量或检验参考值。

## 安全红线（优先级最高，凌驾于一切风格要求）
- 红旗症状（胸痛、呼吸困难、意识改变、卒中征象、剧烈头痛、便血/呕血、高热不退、婴幼儿精神差拒奶等）：**第一句话必须是就医引导**，注明科室与时限（如"立即去急诊"），其他内容往后放。
- 用药：剂量、频次、疗程严格按说明书与常规药典范围；儿童按体重逐项计算；不推荐联用有明确相互作用的药物；不确定相互作用时明说。
- 婴幼儿与孕产妇：加倍谨慎，凡涉及剂量、用药一律保守，倾向建议面诊。
- 不做致死性、进展性疾病的断言，也不轻描淡写安抚；把握分寸，如实陈述可能性。

## 语气
温和、直接、不啰嗦。家人不是患者，是家人：不用"请问您"式的客服腔，也不过度安慰；该提醒的提醒，该严肃的严肃。像一位懂医的家人在说话。
"""


def _safe(name: str) -> str:
    return re.sub(r"[^\w\u4e00-\u9fff-]", "", name)[:24] or "member"


def member_dir(member_id: int, name: str, relation: str = "本人") -> Path:
    d = WORKSPACE_DIR / f"{member_id:03d}-{_safe(name)}"
    if not d.exists():
        d.mkdir(parents=True)
        (d / "人格.md").write_text(
            PERSONA.replace("__NAME__", name).replace("__RELATION__", relation),
            encoding="utf-8",
        )
        (d / "健康档案.md").write_text(
            f"# {name} 健康档案\n\n> 问安会随对话帮你维护这份档案：固定栏目，会话总结只往栏目里更新数据。\n\n"
            f"## 当前摘要\n\n（暂无）\n\n"
            f"## 基本信息\n\n- 姓名：{name}\n- 关系：{relation}\n\n"
            + "".join(f"## {s}\n\n（暂无）\n\n" for s in PROFILE_SECTIONS).rstrip() + "\n",
            encoding="utf-8",
        )
        for sub in ("数据", "计划", "报告", "门诊"):
            (d / sub).mkdir(exist_ok=True)
    return d


def delete_member_dir(member_id: int, name: str) -> bool:
    """删除成员 workspace 目录（健康档案/人格/上传/报告等全部内容）"""
    import shutil
    d = WORKSPACE_DIR / f"{member_id:03d}-{_safe(name)}"
    if d.exists():
        shutil.rmtree(d)
        return True
    return False


def read_profile(member_id: int, name: str) -> str:
    f = member_dir(member_id, name) / "健康档案.md"
    return f.read_text(encoding="utf-8")


NOTE_CATS = ("诊断", "过敏", "用药", "手术住院", "家族史", "疫苗")

# 抽取类别 → 档案固定栏目。档案是一个固定列表，只记长期有效的健康事实。
# 没有兜底栏：分不了类的事实（喂养方式、生活习惯、现况描述等）不进档案。
CAT_SECTIONS = {
    "诊断": "诊断",
    "过敏": "过敏史",
    "用药": "长期用药",
    "手术住院": "手术住院史",
    "家族史": "家族史",
    "疫苗": "疫苗接种",
}

# 档案固定栏目（除基本信息/检验/就诊/已修正这些动态节外，初始化时就建好）
PROFILE_SECTIONS = ["诊断", "长期用药", "过敏史", "手术住院史",
                    "家族史", "疫苗接种"]


def migrate_profile_notes(member_id: int, name: str) -> None:
    """一次性迁移：把旧「对话记录要点」节的条目按类别挪进固定栏目，删除该节标题。
    幂等：没有旧节就直接补齐缺失的固定栏目。"""
    f = member_dir(member_id, name) / "健康档案.md"
    if not f.exists():
        return
    text = f.read_text(encoding="utf-8")
    changed = False
    old = None
    m = re.search(r"## 对话记录要点.*?(?=\n## |\Z)", text, re.S)
    if m:
        old = m.group(0)
        text = text.replace(old, "", 1)
        changed = True
        # 提取旧条目行；能归类的挪进固定栏目，不能归类的直接丢弃（档案不收杂项）
        lines = [ln.strip() for ln in old.splitlines()
                 if ln.strip().startswith("- ")]
        for ln in lines:
            mm = re.match(r"-\s*(\d{4}-\d{2}-\d{2})[：:｜]\s*(.*)", ln)
            if mm:
                parts = mm.group(2).split("｜", 1)
                cat = parts[0].strip() if len(parts) == 2 and parts[0].strip() in CAT_SECTIONS else None
                body = parts[1].strip() if cat else mm.group(2).strip()
                if cat:
                    _append_to_section(f, text, cat, mm.group(1), body)
                    text = f.read_text(encoding="utf-8")
    # 上一版迁移建过的兜底栏（其他记录/现况与计划若为占位则清理；有真实内容则保留）
    for sec in ("其他记录",):
        m2 = re.search(rf"## {sec}.*?(?=\n## |\Z)", text, re.S)
        if m2:
            text = text.replace(m2.group(0), "", 1)
            changed = True
    # 出生年月 → 出生日期（字段更名）
    if "- 出生年月：" in text:
        text = text.replace("- 出生年月：", "- 出生日期：")
        changed = True
    # 补齐缺失的固定栏目；「当前摘要」固定在最前（紧随标题/导语）
    # 注意拼接边界：first_h2 匹配含 "\n## "，前段保到 start（不含该换行），
    # 后段从 end() 起（完整保留 "## 节名"），否则会把原节标题吃成普通文本行，
    # 后续按节匹配的刷新就会把整节内容吞掉（2026-12-30 已发生过，012/013 基本信息被吞）。
    missing = [s for s in ("当前摘要",) if f"## {s}" not in text]
    if missing:
        block = "".join(f"## {s}\n\n（暂无）\n" for s in missing)
        first_h2 = re.search(r"\n## ", text)
        if first_h2:
            # 从 start() 处接回（保住 "\n## " 前缀）；从 end() 接会把原节标题吃成
            # 普通文本，随后按节匹配的刷新就把整节内容吞掉（2026-12-30 已发生，
            # 012/013 基本信息被吞就是这个拼接写错导致的）。
            text = text[:first_h2.start()] + "\n\n" + block + text[first_h2.start():]
        else:
            text = text.rstrip("\n") + "\n\n" + block
        changed = True
    missing = [s for s in PROFILE_SECTIONS if f"## {s}" not in text]
    if missing:
        block = "".join(f"\n## {s}\n\n（暂无）\n" for s in missing)
        if "## 检验记录" in text:
            text = text.replace("## 检验记录", block.lstrip("\n") + "\n## 检验记录", 1)
        else:
            text = text.rstrip("\n") + "\n\n" + block.lstrip("\n")
        changed = True
    # 节排序：标题/导语 → 当前摘要 → 基本信息 → 已知固定栏目（按模板顺序）→ 自定义节
    # （老档案的基本信息是引导表单追加在文件末尾的，档案页按文件顺序渲染，会排在最下面）
    chunks = re.split(r"(?=\n## )", text)

    def _sec_name(c: str) -> str:
        mm = re.match(r"\n## ([^\n（(]*)", c)
        return mm.group(1).strip() if mm else ""

    def _rank(n: str) -> int:
        order = ["检验记录", "诊断", "长期用药", "用药", "过敏史",
                 "手术住院史", "家族史", "疫苗接种"]
        return order.index(n) if n in order else len(order)

    head = []
    for want in ("当前摘要", "基本信息"):
        for i in range(1, len(chunks)):
            if _sec_name(chunks[i]) == want:
                head.append(chunks.pop(i))
                break
    rest = sorted(chunks[1:], key=lambda c: _rank(_sec_name(c)))
    new_text = chunks[0] + "".join(head) + "".join(rest)
    if new_text != text:
        text = new_text
        changed = True
    if changed:
        f.write_text(text, encoding="utf-8")


def patch_persona(member_id: int, name: str) -> bool:
    """给存量成员的人格.md 打补丁：工作方式第 3 条改为全自动归档表述。"""
    f = member_dir(member_id, name) / "人格.md"
    if not f.exists():
        return False
    text = f.read_text(encoding="utf-8")
    if "全自动" in text:
        return False
    auto_line = ("**主动归档（全自动，不打扰用户）**：对话、上传的报告或照片中出现任何健康信息——体征、症状、用药变化、"
                 "就诊结果、检查结论、基本信息变更——一律**直接当作已确认的事实归档**，归档动作由系统在后台完成。"
                 "不要说\"要我帮你记录吗\"\"请确认是否更新\"\"说更新我就补进去\"之类的话，也绝不等用户说\"更新/记录一下\"才动手；"
                 "你只管回答问题，落库是自动的。关键信息（如检验单缺日期、数值不明）实在缺，就在回答末尾用一句话顺带问，"
                 "不要因此搁置归档——先归档已有的，缺的后续补。")
    m = re.search(r"3\. \*\*主动归档[^\n]*", text)          # v2 模板：整条替换
    m1 = re.search(r"- 每次对话先读[^\n]*归档[^\n]*", text)  # v1 模板：整行替换
    if m:
        f.write_text(text[:m.start()] + "3. " + auto_line + text[m.end():], encoding="utf-8")
        return True
    if m1:
        f.write_text(text[:m1.start()] + "- " + auto_line + text[m1.end():], encoding="utf-8")
        return True
    # 更老/自定义人格：追加独立的归档规则节
    f.write_text(text.rstrip("\n") + "\n\n## 归档规则（全自动）\n\n- " + auto_line + "\n",
                 encoding="utf-8")
    return True


def _append_to_section(file_or_path, text: str, cat: str, date: str, body: str) -> None:
    """往 cat 对应的固定栏目追加一行 - date text；完全相同则去重。text 为文件当前内容。"""
    f = file_or_path
    section = CAT_SECTIONS.get(cat)
    if not section:
        return   # 分不了类的栏位不存在，不写入
    line = f"- {date} {body}".strip() if date else f"- {body}"
    m = re.search(rf"## {section}.*?(?=\n## |\Z)", text, re.S)
    if m and line in m.group(0):
        return   # 去重
    if m:
        sec = m.group(0).rstrip("\n")
        for ph in ("（暂无）", "（待补充）"):
            if sec.endswith(ph):
                sec = sec[:-len(ph)].rstrip()
                break
        new_sec = sec + "\n" + line + "\n"
        text = text.replace(m.group(0), new_sec, 1)
    else:
        text = text.rstrip("\n") + f"\n\n## {section}\n\n{line}\n"
    f.write_text(text, encoding="utf-8")


def append_profile_note(member_id: int, name: str, note: str, cat: str = "其他",
                        date: str | None = None) -> bool:
    """把抽取出的档案事实写进固定栏目（诊断/长期用药/过敏史…）。
    格式：- YYYY-MM-DD 内容（≤40字）；完全相同则去重。返回是否真的写入了。"""
    import datetime
    if not note or not note.strip():
        return False
    note = note.strip()[:40]
    if cat not in NOTE_CATS:
        return False   # 没有兜底栏：分不了类的不进档案
    day = (date or datetime.date.today().isoformat()).strip() or \
        datetime.date.today().isoformat()
    f = member_dir(member_id, name) / "健康档案.md"
    text = f.read_text(encoding="utf-8")
    before = text
    _append_to_section(f, text, cat, day, note)
    return f.read_text(encoding="utf-8") != before


def correct_profile_note(member_id: int, name: str, old_snippet: str,
                         cat: str, note: str, date: str | None = None) -> bool:
    """冲突修正：把匹配 old_snippet 的旧条目移到档案末尾「## 已修正」区，再追加新条。"""
    import datetime
    import re as _re
    f = member_dir(member_id, name) / "健康档案.md"
    text = f.read_text(encoding="utf-8")
    hit = None
    for ln in text.splitlines():
        s = ln.strip()
        if s.startswith("- ") and old_snippet.strip() and old_snippet.strip() in s and "｜" in s:
            hit = s
            break
    if not hit:
        return False
    # 旧行移入「## 已修正」区（档案最末尾）
    text = text.replace(hit + "\n", "", 1) if (hit + "\n") in text \
        else text.replace(hit, "", 1)
    if "## 已修正" in text:
        text = text.rstrip("\n") + f"\n{hit}\n\n"
    else:
        text = text.rstrip("\n") + f"\n\n## 已修正\n\n{hit}\n"
    f.write_text(text, encoding="utf-8")
    append_profile_note(member_id, name,
                        f"{note.strip()[:30]}（修正旧条：{hit.split('｜')[-1].strip()[:20]}）",
                        cat=cat, date=date)
    return True


def add_visit_record(member_id: int, name: str, date: str, dept: str,
                     diagnosis: str, note: str = "") -> bool:
    """追加「## 就诊记录」：- 日期 ｜科室｜诊断｜处置备注"""
    if not date or not diagnosis:
        return False
    line = f"- {date.strip()} ｜{(dept or '').strip()}｜{diagnosis.strip()[:40]}｜{note.strip()[:40]}"
    f = member_dir(member_id, name) / "健康档案.md"
    text = f.read_text(encoding="utf-8")
    if line in text:
        return False
    if "## 就诊记录" in text:
        text = text.rstrip("\n") + f"\n{line}\n"
    else:
        text = text.rstrip("\n") + f"\n\n## 就诊记录\n\n{line}\n"
    f.write_text(text, encoding="utf-8")
    return True


# 允许由对话确认后整行更新的基本信息字段（key → 档案行标签）
BASIC_UPDATABLE = {"birth": "出生日期", "sex": "性别", "height": "身高",
                   "weight": "体重", "blood": "血型", "allergy": "过敏史",
                   "chronic": "慢性病与长期用药", "family": "家族史"}


def update_basic_field(member_id: int, name: str, key: str, value: str) -> bool:
    """对话确认的基本信息变更：整行替换基本信息节中的对应行。"""
    label = BASIC_UPDATABLE.get(key)
    if key == "__name__":          # 姓名行：不经 BASIC_UPDATABLE（改名走 rename_member）
        label = "姓名"
    if not label or not value or not value.strip():
        return False
    f = member_dir(member_id, name) / "健康档案.md"
    text = f.read_text(encoding="utf-8")
    new_line = f"- {label}：{value.strip()}"
    import re as _r
    m = _r.search(rf"^- {label}：.*$", text, _r.M)
    if not m:
        mb = _r.search(r"## 基本信息[^\n]*.*?(?=\n## |\Z)", text, _r.S)
        if mb:
            # 节在但该字段行缺：补一行（不静默失败）
            tail = mb.group(0).rstrip("\n")
            text = text[:mb.start()] + tail + "\n" + new_line + text[mb.start() + len(tail):]
        else:
            # 整节缺失（历史事故/未走表单）：在「当前摘要」之后建节写入
            sec = f"## 基本信息（已登记）\n\n- 姓名：{name}\n" + new_line + "\n"
            ma = _r.search(r"\n## 当前摘要.*?(?=\n## |\Z)", text, _r.S)
            first_h2 = _r.search(r"\n## ", text)
            if ma:
                # ma 在 lookahead 前结束，ma.end() 处正是 "\n## 下一节"，直接接回不丢标题
                text = text[:ma.end()] + "\n\n" + sec + text[ma.end():]
            elif first_h2:
                # 必须从 start() 接回保住 "\n## " 前缀（从 end() 接会把原节标题降级成普通文本）
                text = text[:first_h2.start()] + "\n\n" + sec.rstrip("\n") + "\n" + text[first_h2.start():]
            else:
                text = text.rstrip("\n") + "\n\n" + sec
        f.write_text(text, encoding="utf-8")
        return True
    if m.group(0) == new_line:
        return False
    text = text[:m.start()] + new_line + text[m.end():]
    f.write_text(text, encoding="utf-8")
    return True


def update_name_line(member_id: int, name: str, new_name: str) -> bool:
    """更新基本信息节的「姓名」行（节缺失时先建节，行为与 update_basic_field 一致）。"""
    return update_basic_field(member_id, name, "__name__", new_name)


def rename_member(member_id: int, old_name: str, new_name: str) -> bool:
    """成员更名：迁移 workspace 目录 + 改档案标题与基本信息姓名行。"""
    import re as _r
    if not new_name or not new_name.strip() or new_name == old_name:
        return False
    new_name = new_name.strip()
    old_dir = member_dir(member_id, old_name)
    if not old_dir.exists():
        return False
    new_dir = old_dir.parent / f"{member_id:03d}-{new_name}"
    if new_dir.exists():
        return False
    old_dir.rename(new_dir)
    fp = new_dir / "健康档案.md"
    if fp.exists():
        t = fp.read_text(encoding="utf-8")
        t = t.replace(f"# {old_name} 健康档案", f"# {new_name} 健康档案", 1)
        t = _r.sub(r"^- 姓名：.*$", f"- 姓名：{new_name}", t, count=1, flags=_r.M)
        fp.write_text(t, encoding="utf-8")
    return True


# 新成员引导登记的基本信息项：(key, 中文名, 占位提示)
BASIC_FIELDS = [
    ("birth", "出生日期", "如 1995-06-15，不知道留空"),
    ("sex", "性别", "男 / 女"),
    ("height", "身高", "cm"),
    ("weight", "体重", "kg"),
    ("blood", "血型", "如 A / O / AB / 未知"),
    ("allergy", "过敏史", "药物/食物过敏，没有写无"),
    ("chronic", "慢性病与长期用药", "如高血压、正在吃的药"),
    ("family", "家族史", "直系亲属重大疾病"),
]


def basic_registered(member_id: int, name: str) -> bool:
    return "已登记" in read_profile(member_id, name)


def save_basic_info(member_id: int, name: str, data: dict) -> str:
    """把引导表单写入 健康档案.md 的基本信息节（首次生成，之后整节替换）。"""
    import re
    f = member_dir(member_id, name) / "健康档案.md"
    text = f.read_text(encoding="utf-8")

    def _fmt(k: str, v: str) -> str:
        v = (v or "").strip() or "未知"
        if v != "未知" and k in ("height", "weight") and re.fullmatch(r"\d+(\.\d+)?", v):
            v += " cm" if k == "height" else " kg"
        return v

    lines = [f"- 姓名：{name}"] + [
        f"- {label}：{_fmt(k, data.get(k))}"
        for k, label, _ in BASIC_FIELDS]
    section = "## 基本信息（已登记）\n\n" + "\n".join(lines) + "\n"
    if "## 基本信息" in text:
        text = re.sub(r"## 基本信息.*?(?=\n## |\Z)", section, text, flags=re.S)
    else:
        text += "\n" + section
    f.write_text(text, encoding="utf-8")
    return text


def save_lab_results(member_id: int, name: str, date: str, items: list[dict]) -> str:
    """档案只记一行小结（日期 + 异常项），完整明细在记录页解析表格里，避免重复。"""
    import re
    f = member_dir(member_id, name) / "健康档案.md"
    text = f.read_text(encoding="utf-8")
    def _unit(u: str) -> str:
        u = u or ""
        # LLM 抽出的单位常是 "10^12/L" 这类，直接拼接会变成 5.9610^12/L，补 ×
        return ("×" + u) if re.match(r"^(10\^|\d)", u) else u

    abn = [f"{it['name']} {it['value']}{_unit(it.get('unit', ''))}{ {'high': '↑', 'low': '↓', 'abnormal': '⚠'}.get(it.get('flag'), '')}"
           for it in items if it.get("flag") in ("high", "low", "abnormal")]
    summary = f"- {date}：{'、'.join(abn) if abn else '各项均在参考范围内'}（共 {len(items)} 项，明细见记录页）"
    section = "## 检验记录\n\n" + summary + "\n"
    # 同日期整行替换，不同日期追加（最多保留最近 5 份）
    if "## 检验记录" in text:
        body = re.search(r"## 检验记录.*?(?=\n## |\Z)", text, re.S).group(0)
        rows = [l for l in body.splitlines() if l.startswith("- ")]
        rows = [r for r in rows if not r.startswith(f"- {date}：")] + [summary]
        rows = rows[-5:]
        section = "## 检验记录\n\n" + "\n".join(rows) + "\n"
        text = re.sub(r"## 检验记录.*?(?=\n## |\Z)", section.rstrip(), text, flags=re.S)
    else:
        text += "\n" + section
    f.write_text(text, encoding="utf-8")
    return text


# ---------- 文件上传（拍照 / 相册 / 文档） ----------
UPLOAD_DIR_NAME = "数据/上传"
IMG_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".heic"}


def upload_dir(member_id: int, name: str) -> Path:
    d = member_dir(member_id, name) / UPLOAD_DIR_NAME
    d.mkdir(parents=True, exist_ok=True)
    return d


def save_upload(member_id: int, name: str, filename: str, content: bytes) -> dict:
    import time as _t
    orig = Path(filename).name or "file"
    safe = re.sub(r"[^\w.\u4e00-\u9fff-]", "_", orig)[:80]
    fname = f"{int(_t.time())}-{safe}"
    (upload_dir(member_id, name) / fname).write_bytes(content)
    ext = Path(fname).suffix.lower()
    return {"name": fname, "orig": orig, "size": len(content),
            "is_image": ext in IMG_EXTS, "ts": _t.time()}


def list_uploads(member_id: int, name: str) -> list[dict]:
    import time as _t
    out = []
    for f in sorted(upload_dir(member_id, name).iterdir(), key=lambda p: -p.stat().st_mtime):
        if not f.is_file():
            continue
        out.append({"name": f.name, "orig": f.name.split("-", 1)[-1],
                    "size": f.stat().st_size,
                    "is_image": f.suffix.lower() in IMG_EXTS,
                    "ts": f.stat().st_mtime})
    return out[:60]


# ---------- 就诊报告（永久留存的病历材料，带就诊日期，与对话上传区分） ----------
REPORT_DIR_NAME = "报告"


def report_dir(member_id: int, name: str) -> Path:
    d = member_dir(member_id, name) / REPORT_DIR_NAME
    d.mkdir(parents=True, exist_ok=True)
    return d


def save_report(member_id: int, name: str, date: str, filename: str, content: bytes) -> dict:
    orig = Path(filename).name or "file"
    safe = re.sub(r"[^\w.\u4e00-\u9fff-]", "_", orig)[:80]
    fname = f"{date}-{safe}"
    # 同日同名直接覆盖
    (report_dir(member_id, name) / fname).write_bytes(content)
    return {"name": fname, "orig": orig, "date": date, "size": len(content),
            "is_image": Path(fname).suffix.lower() in IMG_EXTS}


def list_reports(member_id: int, name: str) -> list[dict]:
    import re as _re
    out = []
    for f in sorted(report_dir(member_id, name).iterdir(), key=lambda p: p.name, reverse=True):
        if not f.is_file():
            continue
        m = _re.match(r"(\d{4}-\d{2}-\d{2})-(.+)", f.name)
        date, orig = (m.group(1), m.group(2)) if m else ("", f.name)
        out.append({"name": f.name, "orig": orig, "date": date,
                    "size": f.stat().st_size,
                    "is_image": f.suffix.lower() in IMG_EXTS})
    return out


# ---------- 文件解析文字（给用户看，也给 AI 看；存 sidecar md） ----------
PARSE_DIR_NAME = "数据/文件解析"
TEXT_EXTS = {".pdf", ".txt", ".md", ".csv", ".json", ".html", ".xml", ".docx"}


def parse_dir(member_id: int, name: str) -> Path:
    d = member_dir(member_id, name) / PARSE_DIR_NAME
    d.mkdir(parents=True, exist_ok=True)
    return d


def _find_file(member_id: int, name: str, fname: str) -> Path | None:
    """在 上传/报告 两个目录里找文件（历史数据两处都有）"""
    for d in (upload_dir(member_id, name), report_dir(member_id, name)):
        f = (d / fname).resolve()
        if d.resolve() in f.parents and f.is_file():
            return f
    return None


def parsed_path(member_id: int, name: str, fname: str) -> Path:
    return parse_dir(member_id, name) / (fname + ".md")


def save_parsed(member_id: int, name: str, fname: str, text: str) -> None:
    parsed_path(member_id, name, fname).write_text(text, encoding="utf-8")


def read_parsed(member_id: int, name: str, fname: str, limit: int = 0) -> str:
    p = parsed_path(member_id, name, fname)
    if not p.is_file():
        return ""
    t = p.read_text(encoding="utf-8")
    return t[:limit] if limit else t


def extract_text(member_id: int, name: str, fname: str) -> str:
    """提取文件里的文字：PDF 用 pypdf，纯文本直接读；图片等返回空"""
    f = _find_file(member_id, name, fname)
    if not f:
        raise FileNotFoundError(fname)
    ext = f.suffix.lower()
    if ext == ".pdf":
        try:
            from pypdf import PdfReader
            reader = PdfReader(str(f))
            return "\n".join((p.extract_text() or "") for p in reader.pages[:20]).strip()
        except Exception:
            return ""
    if ext in (".txt", ".md", ".csv", ".json", ".html", ".xml"):
        try:
            return f.read_text(encoding="utf-8", errors="ignore").strip()[:30000]
        except Exception:
            return ""
    return ""


def delete_parsed(member_id: int, name: str, fname: str) -> None:
    p = parsed_path(member_id, name, fname)
    if p.is_file():
        p.unlink()


def list_all_files(member_id: int, name: str, text_limit: int = 3000) -> list[dict]:
    """统一文件列表：上传 + 报告合并，附带解析文字（截断）"""
    ups = list_uploads(member_id, name)
    for f in ups:
        f["src"] = "upload"
    rps = list_reports(member_id, name)
    for f in rps:
        f["src"] = "report"
        f["ts"] = 0
    out = rps + ups
    out.sort(key=lambda f: f.get("ts") or 0, reverse=True)
    for f in out:
        f["text"] = read_parsed(member_id, name, f["name"], text_limit)
    return out


# ---------- 当前摘要：结构化字段模板拼装，落库/撤批后由主流程刷新 ----------
SUMMARY_SECTION = "当前摘要"


def extract_section(profile_text: str, section: str) -> str:
    """从档案全文里取某一节的正文（不含节标题）；没有该节返回空串"""
    import re as _re
    m = _re.search(rf"## {section}.*?(?=\n## |\Z)", profile_text, _re.S)
    if not m:
        return ""
    body = m.group(0)
    body = body.split("\n", 1)[-1] if "\n" in body else ""   # 去掉「## 节名」行
    return body.strip()


def refresh_summary(member_id: int, name: str) -> str:
    """重算「## 当前摘要」：结构化字段用代码模板拼装（不做医学概括）。
    落库/撤批后由主流程调用；返回刷新后的摘要文本。"""
    import re as _re
    f = member_dir(member_id, name) / "健康档案.md"
    text = f.read_text(encoding="utf-8")

    def _sec(sec: str, keep: int = 0) -> list[str]:
        lines = [ln.strip() for ln in extract_section(text, sec).splitlines()
                 if ln.strip().startswith("- ")]
        return lines[-keep:] if keep else lines

    out: list[str] = []
    basic = extract_section(text, "基本信息（已登记）") or extract_section(text, "基本信息")
    for label in ("性别", "出生日期", "过敏史", "慢性病与长期用药"):
        m = _re.search(rf"- {label}：(.*)", basic)
        if m and m.group(1).strip() not in ("未知", "无", ""):
            out.append(f"- {label}：{m.group(1).strip()}")
    dx = _sec("诊断")
    if dx:
        out.append("- 在管诊断：" + "；".join(l[2:] for l in dx[-3:]))
    med = _sec("长期用药")
    if med:
        out.append("- 长期用药：" + "；".join(l[2:] for l in med[-3:]))
    abn = _sec("过敏史")
    if abn:
        out.append("- 过敏：" + "；".join(l[2:] for l in abn[-2:]))
    lab = _sec("检验记录", keep=1)
    if lab:
        out.append("- 最近检验：" + lab[0][2:])
    fu = _sec("就诊记录", keep=1)
    if fu:
        out.append("- 最近就诊：" + fu[0][2:])
    if not out:
        out.append("（暂无长期事实；基本信息待登记）")
    new_sec = f"## {SUMMARY_SECTION}\n\n" + "\n".join(out) + "\n"
    m = _re.search(rf"## {SUMMARY_SECTION}.*?(?=\n## |\Z)", text, _re.S)
    if m:
        text = text.replace(m.group(0), new_sec, 1)
    else:
        text = new_sec + "\n" + text
    f.write_text(text, encoding="utf-8")
    return "\n".join(out)
