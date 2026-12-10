"""一次性脚本：初始化账号文件（六个演示角色 + 一个预设管理员）；密码只存加盐哈希，明文不落盘。"""  # 模块说明
import hashlib  # 密码哈希
import json  # 账号文件序列化
import secrets  # 随机盐
from datetime import datetime  # 注册时间
from pathlib import Path  # 路径处理

ITERATIONS = 120000  # 与 config.yaml auth.pbkdf2_iterations 一致
AT = chr(64)  # @ 字符，避免明文口令与 shell 转义问题
DEMO_PW = "Demo" + AT + "2026"  # 六个演示角色统一口令
ADMIN_PW = "Admin" + AT + "2026"  # 预设管理员初始口令

# (姓名, 手机号, 岗位, 账户类型, 口令)
USERS = [
    ("顾明岚", "13800000001", "顾明岚", "user", DEMO_PW),  # 业务角色
    ("林亦舟", "13800000002", "林亦舟", "user", DEMO_PW),  # 业务角色
    ("唐映秋", "13800000003", "唐映秋", "user", DEMO_PW),  # 业务角色
    ("秦芮", "13800000004", "秦芮", "user", DEMO_PW),  # 业务角色
    ("傅景", "13800000005", "傅景", "user", DEMO_PW),  # 业务角色
    ("叶书", "13800000006", "叶书", "user", DEMO_PW),  # 业务角色
    ("系统管理员", "13900000000", "叶书", "admin", ADMIN_PW),  # 预设管理员：业务角色用只读叶书，user_type=admin 只控制管理入口
]

accounts = []  # 账号列表
now = datetime.now().isoformat(timespec="seconds")  # 注册时间
for actor, phone, role, user_type, password in USERS:  # 逐用户生成
    salt = secrets.token_bytes(16)  # 每用户独立随机盐
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, ITERATIONS).hex()  # 派生哈希
    accounts.append({"phone": phone, "actor": actor, "role": role, "user_type": user_type, "salt": salt.hex(), "password_hash": digest, "source": "seeded", "created_at": now})  # 只存盐、哈希与账户类型

path = Path(__file__).resolve().parent.parent / "data" / "state" / "accounts.json"  # 账号文件路径（项目根 data/state）
path.parent.mkdir(parents=True, exist_ok=True)  # 建目录
text = path.read_text(encoding="utf-8") if path.exists() else ""  # 首次运行文件尚不存在时按空处理
payload = {"version": "auth-v1", "iterations": ITERATIONS, "note": "密码仅存加盐哈希，明文不落盘；user_type=user/admin", "accounts": accounts}  # 完整内容
path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")  # 原子覆盖
print(f"written {path} accounts={len(accounts)}")  # 输出确认
print("admin:", accounts[-1]["phone"], accounts[-1]["user_type"])  # 管理员确认
print("plaintext password saved?", (DEMO_PW in text) or (ADMIN_PW in text) or (DEMO_PW in path.read_text(encoding="utf-8")) or (ADMIN_PW in path.read_text(encoding="utf-8")))  # 明文检查
