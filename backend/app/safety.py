"""红旗症状拦截：命中则在回答前插入强制就医引导（医疗审慎，非合规限制）。"""
import re

# (正则, 科室, 时限)
RED_FLAGS: list[tuple[str, str, str]] = [
    (r"胸(口|部|前区|闷|痛).{0,6}(闷|痛|疼|压榨|窒息)|胸闷|胸痛|心前区痛", "心内科", "24 小时内"),
    (r"咯血|呕血|便血|黑便|血便", "消化科/急诊", "当天"),
    (r"(突然|一侧).{0,8}(肢体无力|口角歪|说话不清|面瘫)", "神经内科/急诊", "立即（卒中可能）"),
    (r"呼吸困难|喘不上气|气促加重", "呼吸科/急诊", "当天"),
    (r"高烧不退|持续发烧.{0,10}(3 天|三天)以上|体温.{0,4}4[01]", "发热门诊", "当天"),
    (r"体重.{0,6}(骤降|下降).{0,8}(公斤|kg|斤).{0,10}(内|月)", "内分泌科", "一周内"),
    (r"剧烈头痛|爆炸样头痛|雷击样头痛", "神经内科/急诊", "立即"),
    (r"自伤|不想活|轻生|自杀", "心理危机干预", "立即"),
    (r"意识不清|昏迷|抽搐|惊厥", "急诊", "立即"),
    (r"婴儿.{0,12}(不吃|不哭|精神差|囟门膨隆)|新生儿.{0,8}黄疸.{0,6}加重", "儿科/急诊", "立即"),
]

# 婴幼儿相关：回答需加倍谨慎提示
CHILD_SENSITIVE = re.compile(r"婴儿|新生儿|宝宝|几个月|周岁以内|幼儿")


def check(text: str) -> dict | None:
    """返回 {department, deadline, matched} 或 None。"""
    for pattern, dept, deadline in RED_FLAGS:
        m = re.search(pattern, text)
        if m:
            return {"department": dept, "deadline": deadline, "matched": m.group(0)}
    return None


def is_child_related(text: str) -> bool:
    return bool(CHILD_SENSITIVE.search(text))


RED_FLAG_CARD = (
    "⚠️ **红旗症状提醒**（命中：{matched}）\n\n"
    "这个症状可能提示需要紧急处理的情况，建议**{deadline}前往 {department} 就诊**，"
    "不要先等待线上答复。就医同时我可以帮你整理症状时间线、要问医生的问题清单。"
)
