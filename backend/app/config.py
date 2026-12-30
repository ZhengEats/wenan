"""路径与配置。密码/API key 走 .env，不进 git。"""
import os
import secrets
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent          # backend/
ROOT_DIR = BASE_DIR.parent                                  # private_doctor/
DATA_DIR = BASE_DIR / "data"
FRONTEND_DIR = ROOT_DIR / "frontend"
WORKSPACE_DIR = ROOT_DIR / "workspace" / "members"

DATA_DIR.mkdir(parents=True, exist_ok=True)
WORKSPACE_DIR.mkdir(parents=True, exist_ok=True)

ENV_FILE = BASE_DIR / ".env"


def load_env():
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())


def ensure_password() -> str:
    """首次启动生成管理密码并写入 .env。"""
    load_env()
    pw = os.environ.get("SUWEN_PASSWORD")
    if not pw:
        pw = secrets.token_urlsafe(8)
        with open(ENV_FILE, "a", encoding="utf-8") as f:
            f.write(f"SUWEN_PASSWORD={pw}\n")
        os.environ["SUWEN_PASSWORD"] = pw
    return pw


SUWEN_PASSWORD = ensure_password()
SECRET = os.environ.get("SUWEN_SECRET", SUWEN_PASSWORD)  # 会话签名密钥
# LLM 适配器：mock / deepseek / dsh
LLM_ADAPTER = os.environ.get("SUWEN_LLM_ADAPTER", "mock")
DEEPSEEK_KEY = os.environ.get("SUWEN_DEEPSEEK_KEY", "")
DEEPSEEK_MODEL = os.environ.get("SUWEN_DEEPSEEK_MODEL", "deepseek-chat")
# 图片理解模型（DeepSeek flash 支持视觉；与主模型共用同一个 key）
DEEPSEEK_VISION_MODEL = os.environ.get("SUWEN_VISION_MODEL", "deepseek-flash")
# 博查搜索 API（web_search 工具；空则回退 Bing 抓取）
BOCHA_KEY = os.environ.get("SUWEN_BOCHA_KEY", "")
# dsh 桥接服务地址（LLM_ADAPTER=dsh 时使用）
DSH_BRIDGE_URL = os.environ.get("SUWEN_DSH_BRIDGE", "http://127.0.0.1:37823")
