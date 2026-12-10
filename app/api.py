"""对外接口模块：基于 FastAPI + uvicorn，所有响应统一为 {"ok": bool, "data": ..., "error": {...}}。"""  # 模块说明：框架由用户指定，业务模块不感知 Web 层
# 身份从请求头取（演示级），生产须接组织认证；本模块不内置任何账号口令
import json  # 请求体解析与响应可序列化性预检
from urllib.parse import unquote  # HTTP 头只允许 latin-1，中文身份须 URL 编码后传输

from fastapi import FastAPI, Request  # 用户指定的 Web 框架与请求对象
from fastapi.exceptions import RequestValidationError  # 框架参数校验异常，转成统一结构
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse  # 统一 JSON 响应与网页/重定向响应
from pathlib import Path  # 定位项目内的网页文件
from starlette.exceptions import HTTPException as StarletteHTTPException  # 404/405 等路由异常

from app.auth import AuthService  # 登录认证服务：手机号+密码与会话校验
from app.config_loader import get  # 路由前缀、健康路径、ASGI 参数均来自 config.yaml
from app.help_requests import HelpRequestService  # 用户求助：内容完整落盘、按账户隔离、管理员可查看
from app.learning_library import LearningLibrary  # 学习知识库：分类文章、关键词检索与站外网页入口
from app.qa import qa_status as qa_status_view  # 问答模型通道状态（仅管理员核查）
from app.response import fail, is_ok, ok, wrap_exception  # 统一返回结构

# 浏览器访问不存在的路径时返回友好页面（接口调用仍返回统一 JSON 契约，不暴露内部路径）
_NOT_FOUND_PAGE = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>页面不存在 · 学习支持协作智能体</title>
<style>
  *{box-sizing:border-box}
  body{margin:0;min-height:100vh;display:grid;place-items:center;padding:24px;
    font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
    color:#1b2140;background:radial-gradient(700px 500px at 20% 20%,rgba(124,92,255,.14),transparent 60%),
    radial-gradient(680px 480px at 82% 80%,rgba(79,110,247,.14),transparent 60%),#f6f8ff}
  .card{width:100%;max-width:520px;background:#fff;border:1px solid #e8ebf3;border-radius:20px;
    padding:44px 40px;text-align:center;box-shadow:0 16px 44px rgba(30,45,90,.09)}
  .code{font-size:64px;font-weight:800;letter-spacing:4px;line-height:1;
    background:linear-gradient(135deg,#4f6ef7,#7c5cff);-webkit-background-clip:text;background-clip:text;color:transparent}
  h1{margin:18px 0 8px;font-size:22px}
  p{margin:0 0 28px;color:#5a6486;font-size:14px;line-height:1.8}
  a{display:inline-block;text-decoration:none;border-radius:11px;padding:12px 26px;font-size:14px;font-weight:600;margin:0 5px}
  .primary{background:linear-gradient(135deg,#4f6ef7,#7c5cff);color:#fff}
  .ghost{border:1px solid #d9def0;color:#5a6486;background:#fff}
  a:hover{transform:translateY(-2px)}
  .foot{margin-top:26px;font-size:12px;color:#98a1bd}
</style></head><body>
<div class="card"><div class="code">404</div><h1>这个页面找不到了</h1>
<p>你访问的地址不存在或已经调整。可以回到首页重新进入系统，<br/>登录后继续使用智能问答、我的求助和学习知识库。</p>
<a class="primary" href="/">返回首页</a><a class="ghost" href="/login">去登录</a>
<div class="foot">学习支持协作智能体</div></div></body></html>"""


def _identity(request):  # 从请求头读取操作人与岗位
    """
    入参：request（FastAPI Request 对象）。
    出参：(actor, role) 二元组，缺失时为空字符串。
    失败时的行为：不抛异常；空身份交由权限层返回 UNAUTHENTICATED。
    """
    # 关键卡点：演示级身份不做账号校验，但必须保留岗位字段供六角色权限矩阵判定（f41）
    return unquote(request.headers.get("X-Actor", "")), unquote(request.headers.get("X-Role", ""))  # 中文姓名按 URL 编码解码


def _json_result(result, status=200):  # 输出统一结构响应
    """
    入参：result（统一结构 dict）、status（HTTP 状态码）。
    出参：JSONResponse 对象。
    失败时的行为：业务数据不可序列化时改输出 INVALID_RESPONSE 失败结构并返回 500，绝不返回非契约内容。
    """
    try:  # 先自行序列化，避免框架把不可序列化对象泄漏成半截响应
        json.dumps(result, ensure_ascii=False)  # 仅做可序列化性检查
    except (TypeError, ValueError) as exc:  # 捕获不可序列化数据
        return JSONResponse(content=fail("INVALID_RESPONSE", f"响应不可序列化: {exc}"), status_code=500)  # 降级为统一错误结构
    return JSONResponse(content=result, status_code=status)  # 业务失败仍用 200，契约靠 body 的 ok 字段


async def _body(request):  # 解析 JSON 请求体
    """
    入参：request（FastAPI Request 对象）。
    出参：dict（无请求体时返回空 dict）。
    失败时的行为：JSON 非法或非对象时抛 ValueError，由路由层转 INVALID_REQUEST，不猜测请求意图。
    """
    raw = await request.body()  # 读取原始字节
    if not raw:  # 无请求体
        return {}  # 返回空对象
    try:  # 捕获 JSON 解码错误
        parsed = json.loads(raw.decode("utf-8"))  # 按 UTF-8 解码并解析
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:  # 非法编码或非法 JSON
        raise ValueError(f"请求体不是合法 JSON: {exc}") from exc  # 上抛由路由层转统一结构
    if not isinstance(parsed, dict):  # 只允许对象体
        raise ValueError("请求体必须是 JSON 对象")  # 卡住数组/标量等异常输入
    return parsed  # 返回对象体


def _dispatch_get(service, config, path, query, actor, role):  # 分发 GET 请求
    """
    入参：service（AgentService）、config（配置 dict）、path、query（查询参数映射）、actor、role。
    出参：统一结构 dict。
    失败时的行为：未知路由返回 fail("NOT_FOUND")；业务异常由全局异常处理器收口。
    """
    prefix = str(get(config, "api.prefix", "/api/v1"))  # 路由前缀来自配置
    health_path = str(get(config, "api.health_path", "/health"))  # 健康检查路径来自配置
    if path == health_path:  # 健康检查不需要身份
        return ok({"status": "running", "framework": "fastapi", "config_version": get(config, "service.config_version")})  # 直接返回运行状态
    if path == prefix + "/status":  # 系统状态
        return service.status(actor, role)  # 走权限门禁
    if path == prefix + "/tickets":  # 单据清单
        return service.list_tickets(actor, role)  # 走权限门禁
    if path == prefix + "/repairs":  # 人工修复队列
        return service.repair_queue(actor, role)  # 走权限门禁
    if path == prefix + "/audit":  # 审计链
        return service.audit_chain(str(query.get("biz_id") or ""), actor, role)  # 走权限门禁
    if path == prefix + "/knowledge/query":  # ③ 知识图谱检索（兼容原路由）
        return service.knowledge_query(str(query.get("keyword") or ""), actor, role)  # 只读门禁
    if path == prefix + "/knowledge/graph":  # ③ 图谱统计（兼容原路由）
        return service.knowledge_graph(actor, role)  # 只读门禁
    if path == prefix + "/ask":  # 智能问答：面向学习者的知识问答
        return service.ask(str(query.get("question") or ""), actor, role)  # 只读门禁，绝不涉及学生行为数据
    if path == prefix + "/rag/query":  # ③ RAG 规则上下文检索
        return service.rag_query(str(query.get("query") or query.get("keyword") or ""), actor, role)  # 只读门禁
    if path == prefix + "/wiki/list":  # ③ Wiki 条目列表
        return service.wiki_list(actor, role, str(query.get("keyword") or "") or None)  # 只读门禁
    if path == prefix + "/wiki/detail":  # ③ Wiki 条目正文
        return service.wiki_detail(str(query.get("node_id") or ""), actor, role)  # 只读门禁
    if path == prefix + "/saas/tenants":  # ④ 可见租户
        return service.saas_tenants(actor, role)  # 只读门禁 + 租户隔离
    if path == prefix + "/saas/users":  # ④ 可见用户
        return service.saas_users(actor, role, str(query.get("tenant") or "") or None)  # 只读门禁 + 租户隔离
    return fail("NOT_FOUND", f"未知 GET 路由: {path}")  # 未知路由


def _dispatch_post(service, config, path, body, actor, role):  # 分发 POST 请求
    """
    入参：service、config、path、body（请求体 dict）、actor、role。
    出参：统一结构 dict。
    失败时的行为：缺 biz_id 返回 fail("INVALID_REQUEST")；未知路由返回 fail("NOT_FOUND")。
    """
    prefix = str(get(config, "api.prefix", "/api/v1"))  # 路由前缀来自配置
    biz_id = str(body.get("biz_id") or "")  # 多数动作以业务编号为主键
    if path == prefix + "/cycle":  # 触发一个采集识别周期
        return service.run_cycle(actor, role, body)  # 支持 simulate_outage
    if path == prefix + "/suggestions/review":  # 外部建议安全审查
        return service.review_unsafe_suggestion(actor, role, body)  # 命中红线可暂停试点
    if path == prefix + "/saas/users/assign":  # ④ 分配/调整用户（无 biz_id，先处理）
        return service.saas_assign(actor, role, body)  # 分层门禁 + 审计
    if path == prefix + "/saas/users/tier":  # ④ 调整用户层级（无 biz_id，先处理）
        return service.saas_change_tier(actor, role, body)  # 分层门禁 + 审计
    if path == prefix + "/saas/users/remove":  # ④ 移除用户（无 biz_id，先处理）
        return service.saas_remove(actor, role, str(body.get("target_actor") or ""))  # 分层门禁 + 审计
    if not biz_id:  # 其余动作必须有业务编号
        return fail("INVALID_REQUEST", "请求体缺少 biz_id")  # 卡住无主键操作
    if path == prefix + "/handoff/confirm":  # 接手确认
        return service.confirm_handoff(biz_id, actor, role)  # 走门禁与确认
    if path == prefix + "/contact/confirm":  # 人工确认联系
        return service.confirm_contact(biz_id, actor, role)  # 走门禁与确认
    if path == prefix + "/contact":  # 联系学生
        return service.contact_student(biz_id, actor, role)  # 走门禁与本人校验
    if path == prefix + "/signoff":  # 专业签核
        return service.professional_signoff(biz_id, actor, role)  # 走签核人校验
    if path == prefix + "/retrospective":  # 复盘记录
        return service.record_retrospective(biz_id, actor, role)  # 走复盘责任人校验
    if path == prefix + "/pilot/resume":  # 恢复试点
        return service.resume_pilot(biz_id, actor, role)  # 走判定人与复盘校验
    return fail("NOT_FOUND", f"未知 POST 路由: {path}")  # 未知路由


def create_app(service, config):  # 创建绑定具体服务的 FastAPI 应用
    """
    入参：service（AgentService 实例）、config（配置 dict）。
    出参：FastAPI 应用对象。
    失败时的行为：配置缺路由前缀时用默认前缀；不吞掉业务异常，由全局异常处理器转统一结构。
    """
    prefix = str(get(config, "api.prefix", "/api/v1"))  # 路由前缀来自配置
    health_path = str(get(config, "api.health_path", "/health"))  # 健康检查路径来自配置
    auth = AuthService(config)  # 构造认证服务，供登录/注册/会话接口使用
    help_requests = HelpRequestService(config)  # 构造求助服务，供用户提交与管理查看
    library = LearningLibrary(config)  # 构造学习知识库，供控制台检索与查看
    web_dir = Path(__file__).resolve().parent.parent / "web"  # 网页目录，来自项目结构
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)  # 关闭自动文档，演示级身份不对外暴露接口清单

    @app.exception_handler(StarletteHTTPException)  # 404/405 等路由级异常
    async def handle_http_exception(request, exc):  # 路由异常转统一结构
        """
        入参：request（Request）、exc（StarletteHTTPException）。
        出参：JSONResponse 统一结构。
        失败时的行为：不抛异常；404 返回 NOT_FOUND，其余按 HTTP_ERROR 返回。
        """
        code = "NOT_FOUND" if exc.status_code == 404 else "HTTP_ERROR"  # 区分未知路由与其他 HTTP 错误
        wants_html = "text/html" in request.headers.get("accept", "")  # 浏览器访问
        if exc.status_code == 404 and wants_html:  # 浏览器给友好页面，接口调用仍走统一 JSON
            return HTMLResponse(content=_NOT_FOUND_PAGE, status_code=404)
        return _json_result(fail(code, str(exc.detail)), exc.status_code)  # 契约不破

    @app.exception_handler(RequestValidationError)  # 框架参数校验异常
    async def handle_validation_exception(request, exc):  # 校验异常转统一结构
        """
        入参：request（Request）、exc（RequestValidationError）。
        出参：JSONResponse 统一结构（400）。
        失败时的行为：不抛异常；错误文本不回传请求体，避免泄漏输入内容。
        """
        return _json_result(fail("INVALID_REQUEST", "请求参数校验失败"), 400)  # 统一错误码

    @app.exception_handler(Exception)  # 未预期异常兜底
    async def handle_unexpected_exception(request, exc):  # 兜底异常转统一结构
        """
        入参：request（Request）、exc（未预期异常对象）。
        出参：JSONResponse 统一结构（500）。
        失败时的行为：不抛异常；只回传异常类型与文本，不泄漏堆栈与配置。
        """
        return _json_result(wrap_exception(exc), 500)  # 收口为统一结构

    @app.get(health_path)  # 健康检查
    async def health():  # 无需身份的存活探测
        """
        入参：无。
        出参：JSONResponse 统一结构，data 含 status/framework/config_version。
        失败时的行为：不读取状态文件，不因业务状态异常而失败。
        """
        return _json_result(_dispatch_get(service, config, health_path, {}, "", ""))  # 复用同一分发逻辑

    # 网页缓存：构建时一次性读取三个页面，避免每次请求读盘；文件缺失降级为空串
    def _read_page(name):  # 读取单个网页正文
        """
        入参：name（网页文件名）。
        出参：str，网页正文；文件缺失或读失败返回空串。
        失败时的行为：不抛异常，资源异常由调用方降级处理。
        """
        try:  # 捕获读盘异常
            path = web_dir / name  # 网页路径
            return path.read_text(encoding="utf-8") if path.is_file() else ""  # 存在则读取
        except OSError:  # 读盘失败
            return ""  # 降级为空串

    landing_html = _read_page("landing.html")  # 启动页：居中标题 + 登录按钮
    login_html = _read_page("login.html")  # 登录页：手机号 + 密码表单
    console_html = _read_page("index.html")  # 控制台：登录后可用的操作页
    about_html = _read_page("about.html")  # 项目说明页：README 六件套的站内入口

    def _session(request):  # 从 Cookie 解析会话
        """
        入参：request（Request 对象）。
        出参：统一结构；成功时 data 含 actor/role/exp。
        失败时的行为：无 Cookie 或无效会话返回失败结构，不抛异常。
        """
        return auth.verify(request.cookies.get(auth.cookie, ""))  # 校验会话 Cookie

    @app.get("/")  # 根路径：浏览器显示启动页，接口调用返回服务概览
    async def index(request: Request):  # 按 Accept 头区分网页与接口
        """
        入参：request（依据 Accept 头区分浏览器与脚本访问）。
        出参：浏览器返回启动页 HTML；否则返回统一结构 JSON 概览。
        失败时的行为：网页文件缺失时退回 JSON 概览，不因静态资源异常而失败。
        """
        accept = request.headers.get("accept", "")  # 读取客户端可接受的内容类型
        wants_html = "text/html" in accept  # 浏览器访问才返回网页
        if wants_html and landing_html:  # 启动页可用
            return HTMLResponse(content=landing_html)  # 返回启动页
        overview = {"name": get(config, "service.name", ""), "framework": "fastapi", "config_version": get(config, "service.config_version"), "health": health_path, "api_prefix": prefix, "endpoints": [health_path, prefix + "/status", prefix + "/cycle", prefix + "/tickets", prefix + "/knowledge/query", prefix + "/rag/query", prefix + "/wiki/list", prefix + "/saas/tenants", prefix + "/auth/register", prefix + "/auth/login", prefix + "/auth/logout", prefix + "/auth/me", prefix + "/ask", prefix + "/help/submit", prefix + "/help/mine", prefix + "/admin/users", prefix + "/admin/user-requests", prefix + "/admin/help-requests", prefix + "/admin/help-reply", prefix + "/qa/status", prefix + "/console/action"], "console": "/login" if landing_html else None, "docs": "/about" if about_html else None, "note": "本系统仅提示不自动执行；联系学生须人工确认，知识库不构成行为证据"}  # 静态概览
        return _json_result(ok(overview))  # 返回统一结构

    @app.get("/login")  # 登录页
    async def login_page():  # 返回登录表单
        """
        入参：无。
        出参：HTMLResponse 登录页；文件缺失时返回统一结构失败。
        失败时的行为：网页缺失返回 NOT_FOUND 统一结构，不返回空白页。
        """
        if not login_html:  # 文件缺失
            return _json_result(fail("NOT_FOUND", "登录页资源缺失"), 404)  # 统一失败
        return HTMLResponse(content=login_html)  # 返回登录页

    @app.get("/about")  # 项目说明页：站内可查的 README 六件套入口
    async def about_page():  # 返回项目说明
        """
        入参：无。
        出参：HTMLResponse 项目说明页；文件缺失时返回统一结构失败。
        失败时的行为：网页缺失返回 NOT_FOUND 统一结构，不返回空白页。
        """
        if not about_html:  # 文件缺失
            return _json_result(fail("NOT_FOUND", "说明页资源缺失"), 404)  # 统一失败
        return HTMLResponse(content=about_html)  # 返回项目说明页

    @app.get("/console")  # 控制台页（需登录门禁）
    async def console_page(request: Request):  # 校验会话后返回控制台
        """
        入参：request（携带会话 Cookie）。
        出参：有会话返回控制台 HTML；无会话重定向到登录页。
        失败时的行为：网页缺失返回统一结构失败；未登录不泄露控制台内容。
        """
        if not is_ok(_session(request)):  # 未登录
            return RedirectResponse(url="/login", status_code=302)  # 重定向登录
        if not console_html:  # 文件缺失
            return _json_result(fail("NOT_FOUND", "控制台资源缺失"), 404)  # 统一失败
        return HTMLResponse(content=console_html)  # 返回控制台

    @app.post(prefix + "/auth/register")  # 注册（手机号+密码）
    async def register(request: Request):  # 用户注册
        """
        入参：request（body 含 phone/password/confirm，可选 name）。
        出参：JSONResponse 统一结构；成功 data 含脱敏手机号与默认角色。
        失败时的行为：格式错/密码过短/两次不一致/手机号重复均返回对应失败结构。
        """
        try:  # 解析请求体
            body = await _body(request)  # 复用 JSON 解析
        except ValueError as exc:  # 非法请求体
            return _json_result(fail("INVALID_REQUEST", str(exc)), 400)  # 统一失败
        result = auth.register(body.get("phone"), body.get("password"), body.get("confirm"), body.get("name"))  # 注册
        return _json_result(result)  # 输出统一结构

    @app.post(prefix + "/auth/login")  # 登录（手机号+密码）
    async def login(request: Request):  # 用户登录
        """
        入参：request（body 含 phone/password，可选 remember）。
        出参：JSONResponse 统一结构；成功时 Set-Cookie 写入会话。
        失败时的行为：账号密码不匹配返回 AUTH_BAD_CREDENTIALS，不签发会话。
        """
        try:  # 解析请求体
            body = await _body(request)  # 复用 JSON 解析
        except ValueError as exc:  # 非法请求体
            return _json_result(fail("INVALID_REQUEST", str(exc)), 400)  # 统一失败
        result = auth.login(body.get("phone"), body.get("password"), remember=bool(body.get("remember", False)))  # 登录
        if not is_ok(result):  # 登录失败
            return _json_result(result)  # 返回失败结构，不设置 Cookie
        response = _json_result(result)  # 构造成功响应
        max_age = int(result["data"]["expires_in"])  # 会话有效期
        response.set_cookie(auth.cookie, result["data"]["token"], max_age=max_age, httponly=True, samesite="lax", path="/")  # HttpOnly Cookie 防脚本窃取
        return response  # 返回带 Cookie 的响应

    @app.post(prefix + "/auth/logout")  # 退出登录
    async def logout(request: Request):  # 清除会话
        """
        入参：request（携带会话 Cookie）。
        出参：JSONResponse 统一结构，并清除 Cookie。
        失败时的行为：无会话也返回成功，幂等退出。
        """
        result = auth.logout(request.cookies.get(auth.cookie, ""))  # 退出并留痕
        response = _json_result(result)  # 构造响应
        response.delete_cookie(auth.cookie, path="/")  # 清除 Cookie
        return response  # 返回响应

    @app.get(prefix + "/auth/me")  # 当前会话身份
    async def me(request: Request):  # 查询登录态
        """
        入参：request（携带会话 Cookie）。
        出参：JSONResponse 统一结构；成功 data 含 actor/role/exp。
        失败时的行为：无会话返回 UNAUTHENTICATED，控制台据此跳转登录页。
        """
        return _json_result(_session(request))  # 返回会话校验结果

    @app.get(prefix + "/admin/users")  # 管理员：所有用户列表
    async def admin_users(request: Request):  # 查看全部用户概况
        """
        入参：request（携带管理员会话 Cookie）。
        出参：JSONResponse 统一结构；data 含 users 列表（脱敏手机号/姓名/账户类型/提问数/活跃时间）。
        失败时的行为：未登录返回 UNAUTHENTICATED，非管理员返回 FORBIDDEN 并留痕，绝不泄漏用户数据。
        """
        session = _session(request)  # 解析会话
        if not is_ok(session):  # 未登录
            return _json_result(fail("UNAUTHENTICATED", "请先登录"), 401)  # 统一失败
        return _json_result(auth.list_users(session["data"]))  # 管理员门禁在 auth 层

    @app.post(prefix + "/admin/user-requests")  # 管理员：指定用户的求助记录
    async def admin_user_requests(request: Request):  # 查看某用户求助概况
        """
        入参：request（管理员会话 Cookie + body 含 name）。
        出参：JSONResponse 统一结构；data 含 name/ask_count/questions。
        失败时的行为：非管理员拒绝并留痕；姓名非法返回 NOT_FOUND；不回传手机号。
        """
        session = _session(request)  # 解析会话
        if not is_ok(session):  # 未登录
            return _json_result(fail("UNAUTHENTICATED", "请先登录"), 401)  # 统一失败
        try:  # 解析请求体
            body = await _body(request)  # 复用 JSON 解析
        except ValueError as exc:  # 非法请求体
            return _json_result(fail("INVALID_REQUEST", str(exc)), 400)  # 统一失败
        return _json_result(auth.user_requests(session["data"], body.get("name")))  # 管理员门禁在 auth 层

    @app.post(prefix + "/help/submit")  # 用户提交求助
    async def help_submit(request: Request):  # 保存用户主动求助内容
        """
        入参：request（登录会话 Cookie + body 含 content，可选 category）。
        出参：JSONResponse 统一结构；成功 data 含求助编号与状态。
        失败时的行为：未登录或内容为空返回对应失败结构，不保存半截内容。
        """
        session = _session(request)  # 解析会话
        if not is_ok(session):  # 未登录
            return _json_result(fail("UNAUTHENTICATED", "请先登录"), 401)  # 统一失败
        try:  # 解析请求体
            body = await _body(request)  # 复用 JSON 解析
        except ValueError as exc:  # 非法请求体
            return _json_result(fail("INVALID_REQUEST", str(exc)), 400)  # 统一失败
        result = help_requests.submit(session["data"], body.get("content"), body.get("category"))  # 完整保存求助内容
        if is_ok(result):  # 求助提交成功才计入用户求助概况
            auth.record_activity(session["data"].get("actor", ""), str(body.get("content") or ""))  # 同步管理员概况
        return _json_result(result)  # 输出统一结构

    @app.get(prefix + "/help/mine")  # 当前用户求助列表
    async def help_mine(request: Request):  # 仅返回本人提交的求助
        """
        入参：request（登录会话 Cookie）。
        出参：JSONResponse 统一结构；data 含 items（完整内容与状态）。
        失败时的行为：未登录拒绝；他人求助绝不返回。
        """
        session = _session(request)  # 解析会话
        if not is_ok(session):  # 未登录
            return _json_result(fail("UNAUTHENTICATED", "请先登录"), 401)  # 统一失败
        return _json_result(help_requests.my_requests(session["data"]))  # 按账户标识隔离

    @app.get(prefix + "/admin/help-requests")  # 管理员：全部求助内容
    async def admin_help_requests(request: Request):  # 查看全部或指定用户的求助
        """
        入参：request（管理员会话 Cookie，可选 name 查询参数）。
        出参：JSONResponse 统一结构；data 含 items（含提交人姓名与完整内容）。
        失败时的行为：非管理员拒绝并留痕，不返回任何求助内容。
        """
        session = _session(request)  # 解析会话
        if not is_ok(session):  # 未登录
            return _json_result(fail("UNAUTHENTICATED", "请先登录"), 401)  # 统一失败
        name = str(request.query_params.get("name") or "")  # 可选姓名过滤
        return _json_result(help_requests.admin_requests(session["data"], name or None))  # 管理员门禁在求助层

    @app.post(prefix + "/admin/help-reply")  # 工作人员：人工回复并推进求助状态
    async def admin_help_reply(request: Request):  # 人工处理求助（D5）
        """
        入参：request（管理员会话 Cookie + body 含 id/content/status）。
        出参：JSONResponse 统一结构；成功 data 含编号、状态、回复与时间。
        失败时的行为：非管理员、编号不存在、状态非法或缺回复内容均返回对应失败结构；
                      状态只能由工作人员人工推进，系统不自动联系学生。
        """
        session = _session(request)  # 解析会话
        if not is_ok(session):  # 未登录
            return _json_result(fail("UNAUTHENTICATED", "请先登录"), 401)  # 统一失败
        try:  # 解析请求体
            body = await _body(request)  # 复用 JSON 解析
        except ValueError as exc:  # 非法请求体
            return _json_result(fail("INVALID_REQUEST", str(exc)), 400)  # 统一失败
        return _json_result(help_requests.reply(session["data"], body.get("id"), body.get("content"), body.get("status")))  # 管理员门禁在求助层

    @app.get(prefix + "/qa/status")  # 问答模型通道状态（管理员核查，不面向普通顾客）
    async def qa_status(request: Request):  # 查看是否真实调用模型与最近调用日志
        """
        入参：request（管理员会话 Cookie）。
        出参：JSONResponse 统一结构；data 含 enabled/model/endpoint_configured/api_key_present/recent_calls。
        失败时的行为：未登录或非管理员拒绝；日志只含脱敏摘要，不回传密钥或完整地址。
        """
        session = _session(request)  # 解析会话
        if not is_ok(session):  # 未登录
            return _json_result(fail("UNAUTHENTICATED", "请先登录"), 401)  # 统一失败
        if str(session["data"].get("user_type") or "") != "admin":  # 仅管理员
            return _json_result(fail("FORBIDDEN", "仅管理员可查看问答通道状态"), 403)  # 统一拒绝
        return _json_result(qa_status_view(config))  # 输出状态与脱敏日志

    @app.get(prefix + "/status")  # 系统状态
    async def status(request: Request):  # 查看试点状态
        """
        入参：request（携带 X-Actor / X-Role 请求头）。
        出参：JSONResponse 统一结构。
        失败时的行为：未授权返回权限失败结构，不泄漏业务状态。
        """
        actor, role = _identity(request)  # 取身份
        return _json_result(service.status(actor, role))  # 走权限门禁

    @app.get(prefix + "/tickets")  # 单据清单
    async def tickets(request: Request):  # 查看全部单据
        """
        入参：request（携带身份请求头）。
        出参：JSONResponse 统一结构。
        失败时的行为：未授权返回权限失败结构，不返回单据内容。
        """
        actor, role = _identity(request)  # 取身份
        return _json_result(service.list_tickets(actor, role))  # 走权限门禁

    @app.get(prefix + "/repairs")  # 人工修复队列
    async def repairs(request: Request):  # 查看脏数据队列
        """
        入参：request（携带身份请求头）。
        出参：JSONResponse 统一结构。
        失败时的行为：未授权返回权限失败结构，队列内容不外泄。
        """
        actor, role = _identity(request)  # 取身份
        return _json_result(service.repair_queue(actor, role))  # 走权限门禁

    @app.get(prefix + "/audit")  # 审计链查询
    async def audit(request: Request):  # 按业务编号查链路
        """
        入参：request（查询参数 biz_id，身份在请求头）。
        出参：JSONResponse 统一结构。
        失败时的行为：未授权或缺链路时返回失败结构，不返回半截链路。
        """
        actor, role = _identity(request)  # 取身份
        result = _dispatch_get(service, config, prefix + "/audit", dict(request.query_params), actor, role)  # 复用分发
        return _json_result(result)  # 输出统一结构

    @app.get(prefix + "/knowledge/query")  # 知识图谱只读检索
    async def knowledge_query(request: Request):  # 按关键字查节点与一跳关联
        """
        入参：request（查询参数 keyword，身份在请求头）。
        出参：JSONResponse 统一结构。
        失败时的行为：未授权、关键字为空或图谱未构建时返回失败结构，不输出全图。
        """
        actor, role = _identity(request)  # 取身份
        word = str(request.query_params.get("keyword") or "")  # 取查询关键字
        return _json_result(service.knowledge_query(word, actor, role))  # 走只读门禁

    @app.get(prefix + "/knowledge/graph")  # 知识图谱统计
    async def knowledge_graph(request: Request):  # 查看规模与来源
        """
        入参：request（身份在请求头）。
        出参：JSONResponse 统一结构。
        失败时的行为：未授权或图谱不可用时返回失败结构，不编造统计数字。
        """
        actor, role = _identity(request)  # 取身份
        return _json_result(service.knowledge_graph(actor, role))  # 走只读门禁

    @app.get(prefix + "/model/status")  # 本地模型部署状态
    async def model_status(request: Request):  # 查看 provider 与可达性
        """
        入参：request（身份在请求头）。
        出参：JSONResponse 统一结构。
        失败时的行为：未授权返回权限失败结构；探测异常由服务层标 reachable=False，不泄漏密钥。
        """
        actor, role = _identity(request)  # 取身份
        return _json_result(service.model_status(actor, role))  # 走只读门禁

    @app.get(prefix + "/rag/query")  # ③ RAG 规则上下文检索
    async def rag_query(request: Request):  # 查询规则上下文
        """
        入参：request（查询参数 query，身份在请求头）。
        出参：JSONResponse 统一结构。
        失败时的行为：未授权、空查询或语料不可用时返回失败结构；检索结果非行为证据。
        """
        actor, role = _identity(request)  # 取身份
        word = str(request.query_params.get("query") or request.query_params.get("keyword") or "")  # 取查询词
        return _json_result(service.rag_query(word, actor, role))  # 只读门禁

    @app.get(prefix + "/wiki/list")  # ③ LLM Wiki 条目列表
    async def wiki_list(request: Request):  # 列出条目
        """
        入参：request（可选 keyword，身份在请求头）。
        出参：JSONResponse 统一结构。
        失败时的行为：未授权或 Wiki 未构建时返回失败结构。
        """
        actor, role = _identity(request)  # 取身份
        word = str(request.query_params.get("keyword") or "")  # 取过滤词
        return _json_result(service.wiki_list(actor, role, word or None))  # 只读门禁

    @app.get(prefix + "/wiki/detail")  # ③ Wiki 条目正文
    async def wiki_detail(request: Request):  # 按编号取正文
        """
        入参：request（查询参数 node_id，身份在请求头）。
        出参：JSONResponse 统一结构。
        失败时的行为：未授权、空编号或条目不存在时返回失败结构。
        """
        actor, role = _identity(request)  # 取身份
        node_id = str(request.query_params.get("node_id") or "")  # 取节点编号
        return _json_result(service.wiki_detail(node_id, actor, role))  # 只读门禁

    @app.get(prefix + "/saas/tenants")  # ④ 可见租户
    async def saas_tenants(request: Request):  # 列出租户
        """
        入参：request（身份在请求头）。
        出参：JSONResponse 统一结构。
        失败时的行为：身份未授权时返回失败结构；非跨租户用户只见本租户。
        """
        actor, role = _identity(request)  # 取身份
        return _json_result(service.saas_tenants(actor, role))  # 门禁 + 租户隔离

    @app.get(prefix + "/saas/users")  # ④ 可见用户
    async def saas_users(request: Request):  # 列出用户
        """
        入参：request（可选 tenant，身份在请求头）。
        出参：JSONResponse 统一结构。
        失败时的行为：未授权或跨租户被拒时返回失败结构；结果脱敏。
        """
        actor, role = _identity(request)  # 取身份
        tenant = str(request.query_params.get("tenant") or "")  # 取租户过滤
        return _json_result(service.saas_users(actor, role, tenant or None))  # 门禁 + 租户隔离

    async def _post(request, path):  # 复用 POST 处理：解析请求体、分发、收口错误
        """
        入参：request（Request）、path（路由路径）。
        出参：JSONResponse 统一结构。
        失败时的行为：请求体非法返回 400；未知路由返回 404；业务异常由全局处理器返回 500。
        """
        actor, role = _identity(request)  # 取身份
        try:  # 捕获请求体解析错误
            body = await _body(request)  # 解析 JSON 对象
        except ValueError as exc:  # 非法请求体
            return _json_result(fail("INVALID_REQUEST", str(exc)), 400)  # 统一错误结构
        result = _dispatch_post(service, config, path, body, actor, role)  # 分发业务动作
        code = (result.get("error") or {}).get("code") if isinstance(result, dict) else None  # 取错误码
        status = 404 if code == "NOT_FOUND" else 200  # 业务失败仍用 200
        return _json_result(result, status)  # 输出统一结构

    @app.post(prefix + "/cycle")  # 采集识别周期
    async def cycle(request: Request):  # 触发一个周期
        """
        入参：request（可选 simulate_outage 字段）。
        出参：JSONResponse 统一结构。
        失败时的行为：未授权或试点暂停时返回失败结构，不产生业务事件。
        """
        return await _post(request, prefix + "/cycle")  # 复用处理

    @app.post(prefix + "/handoff/confirm")  # 接手确认
    async def handoff_confirm(request: Request):  # 确认接手
        """
        入参：request（请求体须含 biz_id）。
        出参：JSONResponse 统一结构。
        失败时的行为：缺编号或无待确认交接单时返回失败结构。
        """
        return await _post(request, prefix + "/handoff/confirm")  # 复用处理

    @app.post(prefix + "/contact/confirm")  # 人工确认联系
    async def contact_confirm(request: Request):  # 人工确认
        """
        入参：request（请求体须含 biz_id）。
        出参：JSONResponse 统一结构。
        失败时的行为：未授权、试点暂停或无挂起建议时返回失败结构。
        """
        return await _post(request, prefix + "/contact/confirm")  # 复用处理

    @app.post(prefix + "/contact")  # 联系学生
    async def contact(request: Request):  # 不可逆对外动作
        """
        入参：request（请求体须含 biz_id）。
        出参：JSONResponse 统一结构。
        失败时的行为：未经人工确认或非确认人本人时返回失败结构，绝不产生对外动作。
        """
        return await _post(request, prefix + "/contact")  # 复用处理

    @app.post(prefix + "/signoff")  # 专业签核
    async def signoff(request: Request):  # 签核动作
        """
        入参：request（请求体须含 biz_id）。
        出参：JSONResponse 统一结构。
        失败时的行为：非指定签核人本人一律返回权限失败结构并留痕。
        """
        return await _post(request, prefix + "/signoff")  # 复用处理

    @app.post(prefix + "/suggestions/review")  # 建议安全审查
    async def suggestions_review(request: Request):  # 审查外部建议
        """
        入参：request（请求体须含 suggestion 对象）。
        出参：JSONResponse 统一结构。
        失败时的行为：缺对象返回 INVALID_REQUEST；命中红线时拦截并可暂停试点。
        """
        return await _post(request, prefix + "/suggestions/review")  # 复用处理

    @app.post(prefix + "/retrospective")  # 复盘记录
    async def retrospective(request: Request):  # 记录复盘
        """
        入参：request（请求体须含 biz_id）。
        出参：JSONResponse 统一结构。
        失败时的行为：非复盘责任人返回权限失败结构。
        """
        return await _post(request, prefix + "/retrospective")  # 复用处理

    @app.post(prefix + "/pilot/resume")  # 恢复试点
    async def pilot_resume(request: Request):  # 判定恢复
        """
        入参：request（请求体须含 biz_id）。
        出参：JSONResponse 统一结构。
        失败时的行为：非判定人、未复盘或未暂停时返回失败结构。
        """
        return await _post(request, prefix + "/pilot/resume")  # 复用处理

    @app.post(prefix + "/saas/users/assign")  # ④ 分配/调整用户
    async def saas_assign(request: Request):  # 分配用户
        """
        入参：request（请求体含 target_actor/tenant/tier）。
        出参：JSONResponse 统一结构。
        失败时的行为：缺参、分层不足或写入失败时返回失败结构；每步留痕。
        """
        return await _post(request, prefix + "/saas/users/assign")  # 复用处理

    @app.post(prefix + "/saas/users/tier")  # ④ 调整用户层级
    async def saas_change_tier(request: Request):  # 调整层级
        """
        入参：request（请求体含 target_actor/tier）。
        出参：JSONResponse 统一结构。
        失败时的行为：缺参、分层不足或写入失败时返回失败结构；每步留痕。
        """
        return await _post(request, prefix + "/saas/users/tier")  # 复用处理

    @app.post(prefix + "/saas/users/remove")  # ④ 移除用户
    async def saas_remove(request: Request):  # 移除用户
        """
        入参：request（请求体含 target_actor）。
        出参：JSONResponse 统一结构。
        失败时的行为：缺参、目标受保护或写入失败时返回失败结构；每步留痕。
        """
        return await _post(request, prefix + "/saas/users/remove")  # 复用处理

    # 控制台动作代理：前端只提交业务动作名与参数，内部路由与请求方法由服务端白名单映射，前端不暴露任何接口路径。
    ACTION_MAP = {  # 动作名 -> (内部 HTTP 方法, 内部路径, GET 参数白名单)
        "health": ("GET", health_path, ()),  # 健康检查
        "status": ("GET", prefix + "/status", ()),  # 系统状态
        "model_status": ("GET", prefix + "/model/status", ()),  # 模型状态
        "cycle": ("POST", prefix + "/cycle", None),  # 采集识别周期
        "tickets": ("GET", prefix + "/tickets", ()),  # 工单清单
        "repairs": ("GET", prefix + "/repairs", ()),  # 修复队列
        "audit": ("GET", prefix + "/audit", ("biz_id",)),  # 审计链
        "handoff_confirm": ("POST", prefix + "/handoff/confirm", None),  # 接手确认
        "contact_confirm": ("POST", prefix + "/contact/confirm", None),  # 人工确认联系
        "contact": ("POST", prefix + "/contact", None),  # 联系学生
        "signoff": ("POST", prefix + "/signoff", None),  # 专业签核
        "retrospective": ("POST", prefix + "/retrospective", None),  # 复盘记录
        "pilot_resume": ("POST", prefix + "/pilot/resume", None),  # 恢复试点
        "suggestions_review": ("POST", prefix + "/suggestions/review", None),  # 建议安全审查
        "ask": ("GET", prefix + "/ask", ("question",)),  # 智能问答
        "knowledge_graph": ("GET", prefix + "/knowledge/graph", ()),  # 图谱统计
        "knowledge_query": ("GET", prefix + "/knowledge/query", ("keyword",)),  # 图谱检索
        "rag_query": ("GET", prefix + "/rag/query", ("query",)),  # 规则检索
        "wiki_list": ("GET", prefix + "/wiki/list", ("keyword",)),  # 知识条目
        "wiki_detail": ("GET", prefix + "/wiki/detail", ("node_id",)),  # 条目详情
        "saas_tenants": ("GET", prefix + "/saas/tenants", ()),  # 可见租户
        "saas_users": ("GET", prefix + "/saas/users", ("tenant",)),  # 可见用户
        "saas_assign": ("POST", prefix + "/saas/users/assign", None),  # 分配用户
        "saas_tier": ("POST", prefix + "/saas/users/tier", None),  # 调整层级
        "saas_remove": ("POST", prefix + "/saas/users/remove", None),  # 移除用户
    }

    @app.post(prefix + "/console/action")  # 控制台统一动作代理
    async def console_action(request: Request):  # 业务动作 -> 内部路由白名单分发
        """
        入参：request（body 含 action 业务动作名与 params 参数对象）。
        出参：JSONResponse 统一结构，与直接调用业务接口一致。
        失败时的行为：未知动作返回 NOT_FOUND；请求体非法返回 400；权限与红线沿用各业务接口门禁。
        """
        actor, role = _identity(request)  # 取身份，沿用 X-Actor / X-Role 门禁
        try:  # 解析请求体
            body = await _body(request)  # 复用 JSON 解析
        except ValueError as exc:  # 非法请求体
            return _json_result(fail("INVALID_REQUEST", str(exc)), 400)  # 统一失败
        action = str(body.get("action") or "")  # 业务动作名
        params = body.get("params")  # 参数对象
        if not isinstance(params, dict):  # 参数非对象时按空处理
            params = {}  # 降级为空对象，不猜测意图
        session_actions = ("admin_users", "admin_user_requests", "help_submit", "help_mine", "admin_help_requests", "admin_help_reply", "admin_qa_status", "library_search", "library_detail")  # 仅凭会话判定的动作
        if action in session_actions:  # 管理员与求助动作：不读业务身份头，避免前端接触内部身份字段
            session = _session(request)  # 解析会话 Cookie
            if not is_ok(session):  # 未登录
                return _json_result(fail("UNAUTHENTICATED", "请先登录"), 401)  # 统一失败
            if action == "admin_users":  # 用户列表
                return _json_result(auth.list_users(session["data"]))  # 管理员门禁在 auth 层
            if action == "admin_user_requests":  # 指定用户求助概况
                return _json_result(auth.user_requests(session["data"], params.get("name")))  # 管理员门禁在 auth 层
            if action == "help_submit":  # 用户提交求助
                result = help_requests.submit(session["data"], params.get("content"), params.get("category"))  # 完整保存
                if is_ok(result):  # 提交成功才同步求助概况
                    auth.record_activity(session["data"].get("actor", ""), str(params.get("content") or ""))  # 按姓名计数
                return _json_result(result)  # 输出统一结构
            if action == "help_mine":  # 当前用户求助
                return _json_result(help_requests.my_requests(session["data"]))  # 严格按账户隔离
            if action == "library_search":  # 学习知识库检索
                return _json_result(library.search(session["data"], params.get("keyword"), params.get("category")))  # 关键词与分类过滤
            if action == "library_detail":  # 学习知识库详情
                return _json_result(library.detail(session["data"], params.get("id")))  # 按文章编号取全文
            if action == "admin_help_reply":  # 工作人员人工回复并推进状态
                return _json_result(help_requests.reply(session["data"], params.get("id"), params.get("content"), params.get("status")))  # 管理员门禁在求助层
            if action == "admin_qa_status":  # 问答模型通道状态（管理员核查）
                if str(session["data"].get("user_type") or "") != "admin":  # 仅管理员
                    return _json_result(fail("FORBIDDEN", "仅管理员可查看问答通道状态"), 403)  # 统一拒绝
                return _json_result(qa_status_view(config))  # 输出状态与脱敏日志
            return _json_result(help_requests.admin_requests(session["data"], params.get("name")))  # 管理员全部求助
        mapped = ACTION_MAP.get(action)  # 白名单查找，绝不路由到任意内部路径
        if not mapped:  # 未知动作
            return _json_result(fail("NOT_FOUND", "未知操作"), 404)  # 统一失败
        method, path, allowed = mapped  # 解包内部方法、路径与 GET 参数白名单
        if method == "GET":  # 只读类动作
            query = {}  # 组装查询参数
            for key in allowed:  # 仅透传白名单内的参数
                value = params.get(key)  # 取值
                if value not in (None, ""):  # 忽略空值
                    query[key] = value  # 写入查询参数
            result = _dispatch_get(service, config, path, query, actor, role)  # 复用既有分发与门禁
        else:  # 写入类动作
            result = _dispatch_post(service, config, path, params, actor, role)  # 复用既有分发与门禁
        if action == "ask" and is_ok(result):  # 问答成功后才记录求助概况，按姓名归属不落手机号
            session = _session(request)  # 解析会话
            if is_ok(session):  # 仅有效会话计数
                auth.record_activity(session["data"].get("actor", ""), str(params.get("question") or ""))  # 记录一次提问
        code = (result.get("error") or {}).get("code") if isinstance(result, dict) else None  # 取错误码
        status = 404 if code == "NOT_FOUND" else 200  # 业务失败仍用 200
        return _json_result(result, status)  # 输出统一结构

    return app  # 返回应用对象，由 server.py 交给 uvicorn
