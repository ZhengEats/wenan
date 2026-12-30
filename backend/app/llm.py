"""LLM 适配器：统一接口，Mock 与 dsh 桥接可切换。

- MockAdapter：本地无 key 也能跑通全链路（登录/成员/SSE/红旗），流式输出演示回复。
- DshAdapter：调用 Node 桥接服务（bridge/，调 dsh agent-loop SDK），
  桥接层在服务器上实测后实现；接口先定死，替换不动主流程。
"""
import asyncio
import json
import time
from typing import AsyncIterator

import httpx

from .config import DSH_BRIDGE_URL


class LLMAdapter:
    async def stream(self, member_name: str, system_prompt: str,
                     history: list[dict], message: str,
                     tools: list | None = None, executor=None) -> AsyncIterator[str]:
        raise NotImplementedError


class MockAdapter(LLMAdapter):
    """演示用：分段流式输出一段引用档案结构的模拟答复。"""

    async def stream(self, member_name, system_prompt, history, message,
                     tools=None, executor=None):
        parts = [
            f"已读取 {member_name} 的健康档案，结合既往病史与用药，给你以下参考：\n\n",
            "1. **判断与依据**——结合档案中的记录分析当前情况；\n",
            "2. **用药与干预**——涉及剂量调整请先咨询主治医生；\n",
            "3. **观察与复诊**——留意血压、血糖等指标变化，按时复查。\n\n",
            "*（当前为 Mock 演示模式，配置真实模型 Key 后即可获得个性化回答）*\n",
        ]
        for p in parts:
            await asyncio.sleep(0.15)
            yield p

    async def complete(self, member_name, system_prompt, history, message,
                       tools=None, executor=None):
        """非流式补全（归档抽取用）。Mock 按 system 提示词角色返回固定 JSON，便于本地全链路测试。"""
        import json as _json
        import time as _t
        today = _t.strftime("%Y-%m-%d")
        if "条目化抽取" in system_prompt:
            out = {"worth": True, "reason": "包含检验指标", "data_date": today,
                   "logs": [{"kind": "bp", "label": "血压 135/85",
                             "data": {"value": 135, "value2": 85}}],
                   "labs": {"date": today, "items": [
                       {"name": "尿酸", "value": "418", "unit": "μmol/L",
                        "ref": "208-428", "flag": "normal"}]},
                   "visits": [], "profile_notes": [], "corrections": [],
                   "basic_updates": {}}
        elif "健康数据抽取器" in system_prompt:
            out = {"logs": [{"kind": "weight", "label": "体重 70.5kg",
                             "data": {"value": 70.5}}],
                   "profile_notes": [], "corrections": [],
                   "basic_updates": {}, "visits": []}
        else:
            out = {"worth": False, "reason": "（Mock）该内容无需归档", "logs": [],
                   "labs": None, "visits": [], "profile_notes": [],
                   "corrections": [], "basic_updates": {}}
        yield _json.dumps(out, ensure_ascii=False)


class DshAdapter(LLMAdapter):
    """经 Node 桥接服务调用 dsh agent-loop。桥接服务协议：POST /chat → SSE。"""

    async def stream(self, member_name, system_prompt, history, message,
                     tools=None, executor=None):
        payload = {
            "member": member_name,
            "system": system_prompt,
            "history": history,
            "message": message,
        }
        async with httpx.AsyncClient(timeout=600) as client:
            async with client.stream("POST", f"{DSH_BRIDGE_URL}/chat", json=payload) as resp:
                resp.raise_for_status()
                async for line in resp.aiter_lines():
                    if line.startswith("data:"):
                        data = line[5:].strip()
                        if data and data != "[DONE]":
                            yield json.loads(data).get("delta", "")


class DeepSeekAdapter(LLMAdapter):
    """直连 DeepSeek OpenAI 兼容接口（所有成员共用同一 key）。

    支持工具调用（agent loop）：模型请求 tool_calls 时由 executor 执行，
    结果回填后继续生成，最多 MAX_ROUNDS 轮。
    """

    API = "https://api.deepseek.com/chat/completions"
    MAX_ROUNDS = 5

    async def stream(self, member_name, system_prompt, history, message,
                     tools=None, executor=None):
        async for ch in self.complete(member_name, system_prompt, history,
                                      message, tools, executor):
            yield ch

    async def complete(self, member_name: str, system_prompt: str,
                       history: list[dict], message: str,
                       tools: list | None = None, executor=None) -> AsyncIterator[str]:
        from .config import DEEPSEEK_KEY, DEEPSEEK_MODEL
        if not DEEPSEEK_KEY:
            raise RuntimeError("未配置 SUWEN_DEEPSEEK_KEY（放 backend/.env）")
        messages = ([{"role": "system", "content": system_prompt}] if system_prompt else [])
        messages += list(history) + [{"role": "user", "content": message}]
        headers = {"Authorization": f"Bearer {DEEPSEEK_KEY}"}
        async with httpx.AsyncClient(timeout=600) as client:
            for _ in range(self.MAX_ROUNDS):
                payload = {"model": DEEPSEEK_MODEL, "stream": True, "messages": messages}
                if tools:
                    payload["tools"] = tools
                collected = ""          # 本轮正文
                tcalls: dict[int, dict] = {}   # index -> {id,name,args}
                finish = ""
                async with client.stream("POST", self.API, json=payload,
                                         headers=headers) as resp:
                    if resp.status_code != 200:
                        detail = (await resp.aread()).decode()[:300]
                        raise RuntimeError(f"DeepSeek {resp.status_code}: {detail}")
                    async for line in resp.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        data = line[5:].strip()
                        if data in ("", "[DONE]"):
                            continue
                        try:
                            ch = json.loads(data)["choices"][0]
                        except (KeyError, IndexError, json.JSONDecodeError):
                            continue
                        delta = ch.get("delta") or {}
                        finish = ch.get("finish_reason") or finish
                        if delta.get("content"):
                            collected += delta["content"]
                            yield delta["content"]
                        for tc in delta.get("tool_calls") or []:
                            i = tc.get("index", 0)
                            slot = tcalls.setdefault(i, {"id": "", "name": "", "args": ""})
                            if tc.get("id"):
                                slot["id"] = tc["id"]
                            fn = tc.get("function") or {}
                            if fn.get("name"):
                                slot["name"] = fn["name"]
                            if fn.get("arguments"):
                                slot["args"] += fn["arguments"]
                if not tcalls:
                    return
                # 执行工具并回填，进入下一轮生成
                msg = {"role": "assistant", "content": collected or None,
                       "tool_calls": [{"id": v["id"] or f"call_{i}",
                                       "type": "function",
                                       "function": {"name": v["name"],
                                                    "arguments": v["args"] or "{}"}}
                                      for i, v in sorted(tcalls.items())]}
                messages.append(msg)
                for i, v in sorted(tcalls.items()):
                    try:
                        args = json.loads(v["args"] or "{}")
                    except json.JSONDecodeError:
                        args = {}
                    try:
                        result = await executor(v["name"], args) if executor else ""
                        result = str(result or "（无结果）")
                    except Exception as e:
                        result = f"（工具执行失败：{e}）"
                    messages.append({"role": "tool",
                                     "tool_call_id": v["id"] or f"call_{i}",
                                     "content": result})


def get_adapter(name: str) -> LLMAdapter:
    if name == "dsh":
        return DshAdapter()
    if name == "deepseek":
        return DeepSeekAdapter()
    return MockAdapter()


# ---------- 图片理解（DeepSeek flash 支持视觉，与主 key 共用） ----------

async def vision_transcribe(image_bytes: bytes, mime: str = "image/jpeg") -> str:
    """图片→文字（医疗报告/单据 OCR 向提示词）。不可用时返回空串，不影响上传。"""
    from .config import LLM_ADAPTER, DEEPSEEK_KEY, DEEPSEEK_VISION_MODEL
    if LLM_ADAPTER != "deepseek" or not DEEPSEEK_KEY:
        return ""
    if len(image_bytes) > 15 * 1024 * 1024:
        raise RuntimeError("图片太大（>15MB），无法识别")
    import base64
    b64 = base64.b64encode(image_bytes).decode()
    payload = {
        "model": DEEPSEEK_VISION_MODEL,
        "messages": [
            {"role": "system", "content": (
                "你是医疗资料文字识别助手。把图片里的全部文字内容完整转写出来："
                "检验指标按「指标名：数值 单位（参考区间）」逐行列出；"
                "诊断、用药、结论、建议等按原文顺序转写；保持原有分组结构。"
                "图片模糊或看不清的部分标注（不清）。不要添加图片里没有的内容。")},
            {"role": "user", "content": [
                {"type": "text", "text": "识别这张图片里的全部文字。"},
                {"type": "image_url",
                 "image_url": {"url": f"data:{mime};base64,{b64}"}},
            ]},
        ],
    }
    headers = {"Authorization": f"Bearer {DEEPSEEK_KEY}"}
    async with httpx.AsyncClient(timeout=300) as client:
        r = await client.post("https://api.deepseek.com/chat/completions",
                              json=payload, headers=headers)
        if r.status_code != 200:
            raise RuntimeError(f"DeepSeek vision {r.status_code}: {r.text[:200]}")
        return (r.json()["choices"][0]["message"].get("content") or "").strip()
