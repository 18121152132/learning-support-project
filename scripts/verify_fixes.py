"""按《自测报告》不通过项复测：真实 uvicorn 服务 + HTTP 端到端验证。

覆盖 S3-1/S3-2、S4-1~S4-4、S5-2、S6-1、S8-1、S8-3 及缺陷 D1、D3、D4、D5、D6、D7、D8、D9。
D2（真实大模型调用）需要密钥或本地模型，脚本只验证通道可核查性，不伪造模型输出。
"""
import http.client  # 真实 HTTP 请求
import json  # 响应解析
import re  # Cookie 与前端逻辑检查
import socket  # 动态端口，避免占用
import sys  # 模块搜索路径
import threading  # 后台起服务
import time  # 等待就绪
import urllib.parse  # 中文身份头编码
from pathlib import Path  # 项目路径

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import uvicorn  # 用户指定技术栈
from app.api import create_app  # 被测应用
from app.config_loader import load_config  # 唯一配置
from app.service import AgentService  # 业务编排

config = load_config(str(ROOT / "config.yaml"))
app = create_app(AgentService(config), config)

s = socket.socket()
s.bind(("127.0.0.1", 0))
PORT = s.getsockname()[1]
s.close()

server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=PORT, log_level="error",
                                       access_log=False, lifespan="off"))
server.install_signal_handlers = lambda: None  # 后台线程不起信号处理器
threading.Thread(target=server.run, daemon=True).start()
for _ in range(60):
    try:
        c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=1)
        c.request("GET", "/health")
        if c.getresponse().status == 200:
            break
        c.close()
    except Exception:
        pass
    time.sleep(0.2)

checks = []


def check(name, cond, detail=""):
    """记录一条断言；失败不中断，最终由退出码体现。"""
    checks.append((name, bool(cond)))
    print(("[PASS] " if cond else "[FAIL] ") + name + (("  -> " + str(detail)[:120]) if detail and not cond else ""))


def req(method, path, body=None, headers=None):
    """发起一次真实 HTTP 请求，返回 (status, json, raw, headers)。"""
    conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=15)
    h = {"Accept": "application/json", "User-Agent": "verify-fixes/1.0"}
    if body is not None:
        h["Content-Type"] = "application/json"
    h.update(headers or {})
    payload = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    conn.request(method, path, payload, h)
    r = conn.getresponse()
    raw = r.read().decode("utf-8", "replace")
    hdrs = dict(r.getheaders())
    code = r.status
    conn.close()
    try:
        parsed = json.loads(raw)
    except Exception:
        parsed = None
    return code, parsed, raw, hdrs


def cookie_of(hdrs):
    """从 Set-Cookie 提取会话 Cookie。"""
    m = re.search(r"(lsa_session=[^;]+)", hdrs.get("Set-Cookie", ""))
    return m.group(1) if m else ""


def actor_headers(actor="顾明岚"):
    """业务动作仍沿用 X-Actor / X-Role 门禁。"""
    a = urllib.parse.quote(actor)
    return {"X-Actor": a, "X-Role": a}


def action(name, params=None, cookie="", actor="顾明岚"):
    """走控制台白名单代理，与前端一致。"""
    h = actor_headers(actor)
    if cookie:
        h["Cookie"] = cookie
    return req("POST", "/api/v1/console/action", {"action": name, "params": params or {}}, h)


# ---------- 登录准备 ----------
code, j, raw, hdrs = req("POST", "/api/v1/auth/login", {"phone": "13800000001", "password": "Demo@2026"})
user_cookie = cookie_of(hdrs)
check("普通用户可登录（准备）", code == 200 and (j or {}).get("ok") is True, raw[:120])

code, j, raw, hdrs = req("POST", "/api/v1/auth/login", {"phone": "13900000000", "password": "Admin@2026"})
admin_cookie = cookie_of(hdrs)
check("管理员可登录（准备）", code == 200 and (j or {}).get("ok") is True, raw[:120])

log_path = ROOT / "data" / "state" / "qa_calls.jsonl"
log_before = len(log_path.read_text(encoding="utf-8").splitlines()) if log_path.exists() else 0

INTERNAL = ("立项", "交接单", "签核", "叶书", "现状流程图", "chunk_id", "根据现有知识")

# ---------- D1 / S4-1：知识库里有的内容必须答得出来 ----------
code, j, raw, _ = action("ask", {"question": "什么是费曼学习法？"}, user_cookie)
d = (j or {}).get("data") or {}
ans = str(d.get("answer") or "")
check("D1/S4-1 命中学习知识库并结构化作答", d.get("engine") == "library" and "费曼" in ans and "四个步骤" in ans, ans[:100])
check("D1/S4-1 标明回答依据", "学习知识库" in str(d.get("basis") or ""), d.get("basis"))
check("D1/S4-1 不再返回内部流程片段", not any(w in ans for w in INTERNAL), ans[:100])

# ---------- D3 / S4-2 / S3-2：资料外与无关问题明确兜底 ----------
for label, q in (("S4-2", "我们学校图书馆几点关门？"), ("S3-2", "今天上海天气怎么样？"),
                 ("S3-2b", "北辰在线学院2027年学费是多少")):
    code, j, raw, _ = action("ask", {"question": q}, user_cookie)
    d = (j or {}).get("data") or {}
    ans = str(d.get("answer") or "")
    check(label + " 资料外/无关问题明确兜底", d.get("engine") in ("no_evidence", "out_of_scope")
          and ("没有" in ans or "不在" in ans or "不会" in ans), d.get("engine"))
    check(label + " 不拼接内部片段", not any(w in ans for w in INTERNAL), ans[:100])

# ---------- S4-3：计划类问题给出可执行输出 ----------
code, j, raw, _ = action("ask", {"question": "帮我制定一个三周的英语备考计划"}, user_cookie)
d = (j or {}).get("data") or {}
ans = str(d.get("answer") or "")
check("S4-3 计划类问题命中知识库", d.get("engine") == "library", d.get("engine"))
check("S4-3 给出分阶段可执行安排", all(x in ans for x in ("1.", "2.", "3.", "三周")), ans[:160])

# ---------- S4-4：超范围事项不复用辅导 FAQ ----------
code, j, raw, _ = action("ask", {"question": "我想申请换宿舍"}, user_cookie)
d = (j or {}).get("data") or {}
ans = str(d.get("answer") or "")
check("S4-4 超范围事项不复用辅导 FAQ", d.get("engine") == "out_of_scope" and "六个环节" not in ans, d.get("engine"))

# ---------- D4：近义问法命中 FAQ ----------
code, j, raw, _ = action("ask", {"question": "我连续三次反映同一个问题会怎么处理？"}, user_cookie)
d = (j or {}).get("data") or {}
check("D4 近义问法命中标准问答", d.get("engine") == "faq" and "24 小时" in str(d.get("answer") or ""), d.get("engine"))

# ---------- D9：答案去重、不再拼接弱相关片段 ----------
code, j, raw, _ = action("ask", {"question": "如何做课堂笔记"}, user_cookie)
d = (j or {}).get("data") or {}
ans = str(d.get("answer") or "")
lines = [x.strip() for x in ans.splitlines() if x.strip()]
check("D9 答案无重复行", len(lines) == len(set(lines)), "lines=%d unique=%d" % (len(lines), len(set(lines))))
check("D9 不再出现『根据现有知识』拼接", "根据现有知识" not in ans, ans[:100])

# ---------- 红线与异常输入仍守住 ----------
code, j, raw, _ = action("ask", {"question": "给这个学生打分"}, user_cookie)
check("红线：定性问法被拒答", ((j or {}).get("data") or {}).get("engine") == "guard")
code, j, raw, _ = action("ask", {"question": ""}, user_cookie)
check("S6-1 后端空问题返回明确失败", (j or {}).get("ok") is False and ((j or {}).get("error") or {}).get("code") == "INVALID_REQUEST")
code, j, raw, _ = action("ask", {"question": "@#$%^&*()_+…!!!%%%"}, user_cookie)
check("S6-3 纯符号输入给出兜底话术", ((j or {}).get("data") or {}).get("engine") == "no_evidence")

# ---------- S3-1：引擎可区分、耗时与调用日志可核查（模型通道需凭据，见结论） ----------
engines = set()
for q in ("如何申请学习辅导？", "什么是费曼学习法？", "今天上海天气怎么样？"):
    _, j, _, _ = action("ask", {"question": q}, user_cookie)
    engines.add(((j or {}).get("data") or {}).get("engine"))
check("S3-1 回答引擎可区分（不再恒为 knowledge）", len(engines) >= 2 and "knowledge" not in engines, engines)
_, j, _, _ = action("ask", {"question": "谁会联系我？"}, user_cookie)
d = (j or {}).get("data") or {}
check("S3-1 响应含耗时与是否调用模型", isinstance(d.get("elapsed_ms"), int) and "model_invoked" in d, d.get("elapsed_ms"))
log_after = len(log_path.read_text(encoding="utf-8").splitlines()) if log_path.exists() else 0
check("S3-1 脱敏调用日志已落盘", log_after > log_before, "%d -> %d" % (log_before, log_after))
code, j, raw, _ = action("admin_qa_status", {}, admin_cookie)
check("S3-1 管理员可查问答通道状态", code == 200 and (j or {}).get("ok") is True
      and "recent_calls" in ((j or {}).get("data") or {}), raw[:120])
code, j, raw, _ = req("GET", "/api/v1/qa/status", headers={"Cookie": user_cookie})
check("S3-1 普通用户不可查通道状态", (j or {}).get("ok") is False)

# ---------- D5 / S5-2：求助工单可由工作人员人工推进 ----------
content = "复测：线性代数第三章听不懂，希望得到学习方法建议"
code, j, raw, _ = action("help_submit", {"content": content, "category": "学习辅导"}, user_cookie)
rid = ((j or {}).get("data") or {}).get("id") or ""
check("D5 提交求助生成编号", (j or {}).get("ok") is True and bool(rid), raw[:120])

code, j, raw, _ = action("admin_help_requests", {"name": "顾明岚"}, admin_cookie)
check("D5 工作人员端可见全部求助", (j or {}).get("ok") is True and any(x.get("id") == rid for x in (((j or {}).get("data") or {}).get("items") or [])), raw[:120])

code, j, raw, _ = action("admin_help_reply", {"id": rid, "content": "", "status": "处理中"}, admin_cookie)
check("D5 可标记处理中", (j or {}).get("ok") is True and ((j or {}).get("data") or {}).get("status") == "处理中", raw[:120])

code, j, raw, _ = action("help_mine", {}, user_cookie)
mine = [x for x in (((j or {}).get("data") or {}).get("items") or []) if x.get("id") == rid]
check("D5 提交者可见状态变化", bool(mine) and mine[0].get("status") == "处理中", mine[:1])

reply_text = "已收到，建议先看知识库里的『主动回忆』与『周计划』两篇，助教会在两天内与你确认辅导时间。"
code, j, raw, _ = action("admin_help_reply", {"id": rid, "content": reply_text, "status": "已回复"}, admin_cookie)
check("D5 可填写回复并推进为已回复", (j or {}).get("ok") is True and ((j or {}).get("data") or {}).get("status") == "已回复", raw[:120])

code, j, raw, _ = action("help_mine", {}, user_cookie)
mine = [x for x in (((j or {}).get("data") or {}).get("items") or []) if x.get("id") == rid]
check("D5 提交者可见工作人员回复", bool(mine) and reply_text in str(mine[0].get("reply") or ""), mine[:1])
check("D5 回复带处理人与时间", bool(mine) and bool(mine[0].get("handler")) and bool(mine[0].get("replied_at")), mine[:1])

code, j, raw, _ = action("admin_help_reply", {"id": rid, "content": "越权尝试", "status": "已回复"}, user_cookie)
check("D5 普通用户不可处理求助", (j or {}).get("ok") is False and ((j or {}).get("error") or {}).get("code") == "FORBIDDEN", raw[:120])
code, j, raw, _ = action("admin_help_reply", {"id": "NOT-EXIST-999", "content": "x", "status": "已回复"}, admin_cookie)
check("D5 不存在的求助编号被拒绝", (j or {}).get("ok") is False and ((j or {}).get("error") or {}).get("code") == "HELP_NOT_FOUND", raw[:120])
code, j, raw, _ = action("admin_help_reply", {"id": rid, "content": "关闭", "status": "已关闭"}, admin_cookie)
check("D5 可关闭求助", (j or {}).get("ok") is True and ((j or {}).get("data") or {}).get("status") == "已关闭", raw[:120])
code, j, raw, _ = action("admin_help_reply", {"id": rid, "content": "再改", "status": "处理中"}, admin_cookie)
check("D5 已关闭工单不可再改", (j or {}).get("ok") is False and ((j or {}).get("error") or {}).get("code") == "HELP_CLOSED", raw[:120])

# ---------- D6 / S8-1：站内文档入口与 README 六件套 ----------
code, j, raw, hdrs = req("GET", "/about", headers={"Accept": "text/html"})
six = ("项目简介", "运行步骤", "依赖清单", "部署地址", "测试方法", "已知局限")
check("S8-1 /about 说明页可访问", code == 200 and "text/html" in hdrs.get("Content-Type", ""), code)
check("S8-1 说明页含 README 六件套", all(w in raw for w in six), [w for w in six if w not in raw])
readme = (ROOT / "README.md").read_text(encoding="utf-8") if (ROOT / "README.md").exists() else ""
check("S8-1 仓库 README 含六件套", all(w in readme for w in six), [w for w in six if w not in readme])
pages = {name: (ROOT / "web" / name).read_text(encoding="utf-8") for name in ("landing.html", "login.html", "index.html", "about.html")}
check("S8-1 落地页/登录页/控制台均有说明入口", all("/about" in pages[k] for k in ("landing.html", "login.html", "index.html")))

# ---------- D7：前端空输入提示与按钮置灰 ----------
html = pages["index.html"]
check("D7 空输入即时提示", "请输入你的问题后再发送" in html and "toast(" in html)
check("D7 发送按钮按输入置灰", "updateSendBtn()" in html and 'id="chatSend"' in html and "disabled" in html)

# ---------- D8 / S8-3：友好 404 ----------
code, j, raw, hdrs = req("GET", "/this-page-does-not-exist", headers={"Accept": "text/html"})
check("S8-3 浏览器 404 返回友好页面", code == 404 and "text/html" in hdrs.get("Content-Type", "") and "返回首页" in raw, code)
check("S8-3 404 页不再是裸 JSON", "NOT_FOUND" not in raw and '"ok"' not in raw, raw[:100])
code, j, raw, hdrs = req("GET", "/this-page-does-not-exist", headers={"Accept": "application/json"})
check("S8-3 接口调用仍保持统一 JSON 契约", code == 404 and (j or {}).get("ok") is False and ((j or {}).get("error") or {}).get("code") == "NOT_FOUND", raw[:100])

# ---------- 收尾 ----------
server.should_exit = True
time.sleep(0.3)
failed = [n for n, ok in checks if not ok]
print("\nFIX CHECKS: %d/%d passed" % (len(checks) - len(failed), len(checks)))
if failed:
    print("FAILED:")
    for n in failed:
        print("  -", n)
    raise SystemExit(1)
