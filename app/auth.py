"""认证模块：手机号+密码登录、HMAC 签名会话、手机号脱敏、登录审计。"""  # 模块说明：只依赖标准库与本包模块，不引入任何新框架或中间件
# 密钥不落盘：会话签名密钥进程内随机生成，重启即失效；密码只存加盐哈希，明文绝不落盘
import base64  # 会话载荷的 base64url 编解码
import hashlib  # PBKDF2 密码哈希与 HMAC 摘要
import hmac  # HMAC 签名与恒定时间比较，防时序侧信道
import json  # 账号文件与会话载荷序列化
import re  # 手机号格式校验
import secrets  # 随机盐、随机 nonce 与进程内签名密钥
import time  # 会话过期时间
from pathlib import Path  # 账号文件路径

from app.audit import AuditTrail  # 登录行为留痕，复用现有审计对象
from app.config_loader import get  # 配置读取：有效期、迭代次数、cookie 名均来自 config.yaml
from app.response import fail, is_ok, ok  # 统一返回结构

_SECRET = None  # 模块级进程内签名密钥，首次使用时生成，不写入任何文件


def _session_secret():  # 返回进程内签名密钥
    """
    入参：无。
    出参：bytes，32 字节随机密钥。
    失败时的行为：首次调用生成密钥，进程内复用；重启后密钥变化，旧会话自然失效。
    """
    global _SECRET  # 引用模块级密钥
    if _SECRET is None:  # 首次使用
        _SECRET = secrets.token_bytes(32)  # 随机生成，不落盘
    return _SECRET  # 返回密钥


def hash_password(password, salt, iterations):  # 计算密码哈希
    """
    入参：password（明文密码）、salt（bytes 盐）、iterations（int 迭代次数）。
    出参：str，十六进制哈希。
    失败时的行为：参数非法时由 hashlib 抛异常，由调用方处理，不在此吞掉。
    """
    return hashlib.pbkdf2_hmac("sha256", str(password).encode("utf-8"), salt, iterations).hex()  # PBKDF2-HMAC-SHA256


def mask_phone(phone):  # 手机号脱敏展示
    """
    入参：phone（手机号字符串）。
    出参：脱敏字符串（前 3 后 4，中间星号）。
    失败时的行为：不足 7 位全部打星，不抛异常。
    """
    text = str(phone or "")  # 统一为字符串
    if len(text) < 7:  # 长度不足
        return "*" * len(text)  # 全部打星
    return text[:3] + "****" + text[-4:]  # 保留前 3 后 4


class AuthService:  # 认证服务对象，所有公开方法返回统一结构
    """认证服务；账号来自账号文件，参数来自 config.yaml，无外部连接。"""  # 类说明：无状态会话

    def __init__(self, config):  # 初始化依赖
        """
        入参：config（配置 dict）。
        出参：无（构造 AuthService 实例）。
        失败时的行为：路径配置非法由 abs_path 抛 ConfigError，不降级为默认口令。
        """
        self.config = config  # 保存配置
        self.ttl = int(get(config, "auth.session_ttl_seconds", 28800))  # 会话有效期来自配置
        self.iterations = int(get(config, "auth.pbkdf2_iterations", 120000))  # 密码迭代次数来自配置
        self.cookie = str(get(config, "auth.cookie_name", "lsa_session"))  # Cookie 名来自配置
        self.min_len = int(get(config, "auth.password_min_length", 6))  # 密码最小长度来自配置（须大于 6 位则配 7）
        self.accounts_path = Path(__file__).resolve().parent.parent / str(get(config, "paths.accounts_store", "data/state/accounts.json"))  # 账号文件路径来自配置
        self.activity_path = Path(__file__).resolve().parent.parent / str(get(config, "paths.user_activity", "data/state/user_activity.json"))  # 用户活动记录路径来自配置
        self.admin_phone = str(get(config, "auth.admin_phone", ""))  # 预设管理员手机号来自配置，不硬编码在代码里

    def _load_accounts(self):  # 读取账号文件
        """
        入参：无。
        出参：统一结构；data 含 accounts（账号列表）。
        失败时的行为：文件缺失或坏 JSON 返回 fail("AUTH_STORE_INVALID")，不猜测账号。
        """
        try:  # 捕获读取与解析异常
            if not self.accounts_path.exists():  # 文件缺失
                return fail("AUTH_STORE_INVALID", "账号文件不存在，请先初始化演示账号")  # 明确失败
            data = json.loads(self.accounts_path.read_text(encoding="utf-8"))  # 读取账号
            accounts = data.get("accounts") if isinstance(data, dict) else None  # 取账号列表
            if not isinstance(accounts, list):  # 结构校验
                return fail("AUTH_STORE_INVALID", "账号文件缺少 accounts 列表")  # 拒绝半成品
            return ok({"accounts": accounts})  # 返回账号列表
        except Exception as exc:  # 坏 JSON 或路径异常
            return fail("AUTH_STORE_INVALID", f"{type(exc).__name__}: {exc}")  # 不泄漏明文密码

    def validate_password(self, password):  # 校验密码长度
        """
        入参：password（明文密码）。
        出参：统一结构；成功时 data 含 length。
        失败时的行为：密码不足最小长度返回 fail("AUTH_WEAK_PASSWORD")，提示需大于 6 位。
        """
        text = str(password or "")  # 统一为字符串
        if len(text) < self.min_len:  # 长度不足
            return fail("AUTH_WEAK_PASSWORD", f"密码需大于 {self.min_len - 1} 位（当前 {len(text)} 位）")  # 明确提示位数
        return ok({"length": len(text)})  # 返回长度

    def register(self, phone, password, confirm, name=None):  # 手机号注册
        """
        入参：phone（手机号）、password（明文密码）、confirm（确认密码）、name（用户姓名，可选）。
        出参：统一结构；成功时 data 含 phone_masked/actor/role。
        失败时的行为：手机号格式错、密码过短、两次不一致、手机号已注册均返回对应统一失败并写审计 denied；明文密码绝不落盘。
        """
        phone = str(phone or "").strip()  # 去空白
        password = str(password or "")  # 明文密码只在内存中使用
        confirm = str(confirm or "")  # 确认密码
        if not re.fullmatch(r"1\d{10}", phone):  # 手机号格式校验
            self._audit(phone, "unknown", "unknown", "register", "denied", "手机号格式错误")  # 留痕
            return fail("AUTH_BAD_PHONE", "请输入 11 位手机号")  # 统一失败
        weak = self.validate_password(password)  # 密码长度校验
        if not is_ok(weak):  # 过短
            self._audit(phone, "unknown", "unknown", "register", "denied", "密码过短")  # 留痕
            return weak  # 透传明确提示
        if password != confirm:  # 两次输入不一致
            self._audit(phone, "unknown", "unknown", "register", "denied", "两次密码不一致")  # 留痕
            return fail("AUTH_PASSWORD_MISMATCH", "两次输入的密码不一致")  # 统一失败
        loaded = self._load_accounts()  # 读取账号
        if not is_ok(loaded):  # 账号库异常
            return loaded  # 透传失败
        accounts = loaded["data"]["accounts"]  # 账号列表
        if any(str(a.get("phone", "")) == phone for a in accounts):  # 手机号重复
            self._audit(phone, "unknown", "unknown", "register", "denied", "手机号已注册")  # 留痕
            return fail("AUTH_PHONE_EXISTS", "该手机号已注册，请直接登录")  # 统一失败
        actor = str(name or "").strip() or ("注册用户" + phone[-4:])  # 姓名缺省用手机后四位
        salt = secrets.token_bytes(16)  # 每用户独立随机盐
        digest = hash_password(password, salt, self.iterations)  # 派生加盐哈希
        accounts.append({"phone": phone, "actor": actor, "role": "叶书", "user_type": "user", "salt": salt.hex(), "password_hash": digest, "source": "registered", "created_at": __import__("datetime").datetime.now().isoformat(timespec="seconds")})  # 新账号固定为普通用户 user_type=user，杜绝自我提权；岗位仍为最小权限叶书
        written = self._save_accounts(accounts)  # 原子落盘
        if not is_ok(written):  # 写入失败
            return written  # 透传
        self._audit(phone, actor, "叶书", "register", "success")  # 注册成功留痕
        return ok({"phone_masked": mask_phone(phone), "actor": actor, "role": "叶书", "user_type": "user"})  # 返回脱敏信息，不含密码

    def _save_accounts(self, accounts):  # 原子写入账号文件
        """
        入参：accounts（账号列表）。
        出参：统一结构；data 含 path。
        失败时的行为：写失败返回 fail("AUTH_STORE_WRITE_FAILED")，不破坏原文件。
        """
        try:  # 捕获写盘异常
            existing = {}  # 保留原元信息
            if self.accounts_path.exists():  # 已有文件
                existing = json.loads(self.accounts_path.read_text(encoding="utf-8"))  # 读取元信息
            payload = {"version": "auth-v1", "iterations": self.iterations, "note": existing.get("note", "密码仅存加盐哈希，明文不落盘"), "accounts": accounts}  # 组装完整内容
            tmp = self.accounts_path.with_suffix(".json.tmp")  # 临时文件
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")  # 先写临时
            tmp.replace(self.accounts_path)  # 原子替换
            return ok({"path": str(self.accounts_path)})  # 返回路径
        except Exception as exc:  # 写失败
            return fail("AUTH_STORE_WRITE_FAILED", f"{type(exc).__name__}: {exc}")  # 不破坏原文件

    def login(self, phone, password, remember=False):  # 手机号+密码登录
        """
        入参：phone（手机号）、password（明文密码，仅内存中使用）、remember（是否延长会话）。
        出参：统一结构；成功时 data 含 token/actor/role/expires_in/phone_masked。
        失败时的行为：账号不存在、格式错、密码错均返回统一失败并写审计 denied；绝不回传明文密码或完整手机号。
        """
        phone = str(phone or "").strip()  # 去空白
        password = str(password or "")  # 明文密码只在内存中使用，不落盘、不回传
        if not re.fullmatch(r"1\d{10}", phone):  # 手机号格式校验（11 位大陆号码）
            self._audit(phone, "unknown", "unknown", "login", "denied", "手机号格式错误")  # 留痕，脱敏
            return fail("AUTH_BAD_PHONE", "请输入 11 位手机号")  # 统一失败
        loaded = self._load_accounts()  # 读取账号
        if not is_ok(loaded):  # 账号库异常
            return loaded  # 透传失败
        matched = None  # 命中的账号
        for item in loaded["data"]["accounts"]:  # 遍历账号
            if str(item.get("phone", "")) == phone:  # 按手机号匹配
                matched = item  # 记录账号
                break  # 停止查找
        if not matched:  # 账号不存在
            self._audit(phone, "unknown", "unknown", "login", "denied", "账号不存在")  # 留痕（脱敏手机号）
            return fail("AUTH_BAD_CREDENTIALS", "手机号或密码错误")  # 不区分账号与密码错误，避免枚举
        actor = str(matched.get("actor", ""))  # 操作人来自账号文件
        role = str(matched.get("role", ""))  # 岗位来自账号文件
        user_type = "admin" if phone == self.admin_phone else str(matched.get("user_type", "user"))  # 账户类型：预设管理员手机号优先，其余按账号字段（缺省 user）
        try:  # 计算密码哈希
            salt = bytes.fromhex(str(matched.get("salt", "")))  # 盐来自账号文件
            expected = str(matched.get("password_hash", ""))  # 期望哈希来自账号文件
            actual = hash_password(password, salt, self.iterations)  # 计算哈希
        except Exception:  # 盐或哈希损坏
            self._audit(phone, actor, role, "login", "denied", "账号凭据损坏")  # 留痕
            return fail("AUTH_STORE_INVALID", "账号凭据损坏，请联系管理员")  # 不猜语义
        if not hmac.compare_digest(actual, expected):  # 恒定时间比较，防时序侧信道
            self._audit(phone, actor, role, "login", "denied", "密码错误")  # 留痕（脱敏手机号）
            return fail("AUTH_BAD_CREDENTIALS", "手机号或密码错误")  # 统一失败文案
        account_key = self._account_key(phone, str(matched.get("salt", "")))  # 稳定账户标识：不落明文手机号，用于求助内容归属
        token = self.issue(actor, role, user_type=user_type, remember=remember, account_key=account_key)  # 签发会话 token，携带账户类型与账户标识
        self._audit(phone, actor, role, "login", "success")  # 成功也留痕
        return ok({"token": token, "actor": actor, "role": role, "user_type": user_type, "expires_in": self._ttl(remember), "phone_masked": mask_phone(phone)})  # 返回身份、账户类型与脱敏手机号

    def _account_key(self, phone, salt):  # 生成不泄漏手机号的稳定账户标识
        """
        入参：phone（手机号）、salt（账号文件中的独立随机盐）。
        出参：str，十六进制标识；同账号登录后保持不变，用于求助记录归属。
        失败时的行为：参数为空时仍按字符串处理，不抛异常。
        """
        return hashlib.sha256((str(phone or "") + "|" + str(salt or "")).encode("utf-8")).hexdigest()  # 手机号+账号盐派生，不回传、不落明文

    def issue(self, actor, role, user_type="user", remember=False, account_key=""):  # 签发 HMAC 会话 token
        """
        入参：actor（操作人）、role（岗位）、user_type（账户类型 user/admin）、remember（是否延长有效期）、account_key（账户标识）。
        出参：token 字符串（payload.signature，base64url 编码）。
        失败时的行为：actor/role 为空时抛 ValueError，由接口层转统一结构。
        """
        if not actor or not role:  # 必填身份
            raise ValueError("签发会话缺少 actor/role")  # 不签发半截身份
        payload = {"actor": actor, "role": role, "user_type": str(user_type or "user"), "account_key": str(account_key or ""), "exp": int(time.time()) + self._ttl(remember), "nonce": secrets.token_hex(8)}  # 载荷含随机 nonce、账户类型与账户标识
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")  # 确定性序列化
        body = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")  # base64url 去填充
        sig = hmac.new(_session_secret(), body.encode("ascii"), hashlib.sha256).hexdigest()  # HMAC 签名
        return f"{body}.{sig}"  # 拼接 token

    def verify(self, token):  # 校验会话 token
        """
        入参：token（Cookie 中的会话字符串）。
        出参：统一结构；成功时 data 含 actor/role/exp。
        失败时的行为：空 token、格式错、签名不符、过期均返回 fail("UNAUTHENTICATED")，不抛异常。
        """
        if not token or not isinstance(token, str) or "." not in token:  # 格式检查
            return fail("UNAUTHENTICATED", "未提供有效会话")  # 统一失败
        body, sig = token.split(".", 1)  # 拆分载荷与签名
        expected = hmac.new(_session_secret(), body.encode("ascii"), hashlib.sha256).hexdigest()  # 重算签名
        if not hmac.compare_digest(sig, expected):  # 签名校验
            return fail("UNAUTHENTICATED", "会话签名无效")  # 拒绝伪造
        try:  # 解析载荷
            raw = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))  # 补填充后解码
            payload = json.loads(raw.decode("utf-8"))  # 解析 JSON
        except Exception:  # 解码或解析失败
            return fail("UNAUTHENTICATED", "会话内容无效")  # 统一失败
        if int(payload.get("exp", 0)) <= int(time.time()):  # 过期检查
            return fail("SESSION_EXPIRED", "会话已过期，请重新登录")  # 明确过期
        actor = str(payload.get("actor", ""))  # 取操作人
        role = str(payload.get("role", ""))  # 取岗位
        user_type = str(payload.get("user_type", "user"))  # 取账户类型，缺省按普通用户（最小权限）
        account_key = str(payload.get("account_key", ""))  # 取账户标识，缺省为空
        if not actor or not role:  # 身份字段校验
            return fail("UNAUTHENTICATED", "会话身份不完整")  # 拒绝半截身份
        return ok({"actor": actor, "role": role, "user_type": user_type, "account_key": account_key, "exp": int(payload["exp"])})  # 返回身份、账户标识与账户类型

    def _require_admin(self, session):  # 管理员门禁：仅 user_type=admin 放行
        """
        入参：session（verify 成功后的统一结构 data）。
        出参：统一结构；管理员时 ok，否则 fail("FORBIDDEN")。
        失败时的行为：会话非管理员一律拒绝并留痕，不泄漏任何用户数据。
        """
        if str((session or {}).get("user_type", "")) != "admin":  # 非管理员
            self._audit("", str((session or {}).get("actor", "")), str((session or {}).get("role", "")), "admin_denied", "denied", "非管理员访问")  # 越权留痕
            return fail("FORBIDDEN", "仅管理员可查看此信息")  # 统一拒绝
        return ok({})  # 放行

    def record_activity(self, actor, question):  # 记录一次用户提问（求助概况的数据来源）
        """
        入参：actor（登录姓名，账号内唯一）、question（用户提问文本，仅存问题摘要）。
        出参：统一结构；成功时 data 含 count。
        失败时的行为：写盘失败静默退化，不影响问答主流程；只按姓名归属，绝不存手机号或密码。
        """
        try:  # 记录失败不影响问答
            data = {}  # 活动表
            if self.activity_path.exists():  # 已有记录
                data = json.loads(self.activity_path.read_text(encoding="utf-8"))  # 读取
            key = str(actor or "未知用户")  # 用登录姓名作键，账号内唯一，绝不落手机号
            entry = data.get(key) or {"ask_count": 0, "questions": [], "last_at": ""}  # 该用户记录
            entry["ask_count"] = int(entry.get("ask_count", 0)) + 1  # 提问数 +1
            questions = entry.get("questions") or []  # 历史问题
            questions.append({"q": str(question or "")[:80], "at": __import__("datetime").datetime.now().isoformat(timespec="seconds")})  # 追加问题摘要与时间
            entry["questions"] = questions[-20:]  # 只留最近 20 条，避免无限增长
            entry["last_at"] = __import__("datetime").datetime.now().isoformat(timespec="seconds")  # 最近活跃时间
            data[key] = entry  # 写回
            tmp = self.activity_path.with_suffix(".json.tmp")  # 临时文件
            tmp.parent.mkdir(parents=True, exist_ok=True)  # 确保目录
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")  # 先写临时
            tmp.replace(self.activity_path)  # 原子替换
            return ok({"count": entry["ask_count"]})  # 返回计数
        except Exception:  # 写失败
            return fail("ACTIVITY_WRITE_FAILED", "活动记录写入失败")  # 不阻断问答

    def list_users(self, session):  # 管理员：列出所有用户（脱敏）+ 求助概况
        """
        入参：session（verify 成功后的 data）。
        出参：统一结构；data 含 users（脱敏手机号、姓名、账户类型、求助条数、最近活跃）。
        失败时的行为：非管理员拒绝并留痕；活动表坏损时按空处理，不阻断用户列表。
        """
        gate = self._require_admin(session)  # 管理员门禁
        if not is_ok(gate):  # 非管理员
            return gate  # 拒绝
        loaded = self._load_accounts()  # 读取账号
        if not is_ok(loaded):  # 账号库异常
            return loaded  # 透传
        activity = {}  # 活动表
        try:  # 读取活动表，坏损按空
            if self.activity_path.exists():  # 存在
                activity = json.loads(self.activity_path.read_text(encoding="utf-8"))  # 读取
        except Exception:  # 坏损
            activity = {}  # 按空处理
        users = []  # 汇总列表
        for a in loaded["data"]["accounts"]:  # 遍历账号
            phone = str(a.get("phone", ""))  # 手机号
            masked = mask_phone(phone)  # 脱敏
            name = str(a.get("actor", ""))  # 姓名（活动表按键）
            act = activity.get(name) or {}  # 该用户活动，按姓名匹配
            users.append({  # 单用户概况，全部脱敏，不含密码与完整手机号
                "phone_masked": masked,  # 脱敏手机号
                "name": name,  # 姓名
                "user_type": "admin" if phone == self.admin_phone else str(a.get("user_type", "user")),  # 账户类型
                "ask_count": int(act.get("ask_count", 0)),  # 提问/求助条数
                "last_at": str(act.get("last_at", "")),  # 最近活跃时间
                "created_at": str(a.get("created_at", "")),  # 注册时间
            })  # 加入列表
        self._audit("", str(session.get("actor", "")), str(session.get("role", "")), "admin_list_users", "success")  # 管理操作留痕
        return ok({"users": users, "total": len(users)})  # 返回用户列表

    def user_requests(self, session, name):  # 管理员：查看指定用户的求助记录（问题摘要）
        """
        入参：session（verify 成功后的 data）、name（姓名，来自列表）。
        出参：统一结构；data 含 name/ask_count/questions。
        失败时的行为：非管理员拒绝；姓名不在账号表返回 NOT_FOUND；绝不回传手机号或密码。
        """
        gate = self._require_admin(session)  # 管理员门禁
        if not is_ok(gate):  # 非管理员
            return gate  # 拒绝
        key = str(name or "").strip()  # 姓名
        loaded = self._load_accounts()  # 读取账号以校验姓名
        if not is_ok(loaded) or not any(str(a.get("actor", "")) == key for a in loaded["data"]["accounts"]):  # 姓名不在账号表
            return fail("NOT_FOUND", "用户不存在")  # 拒绝任意姓名
        activity = {}  # 活动表
        try:  # 读取活动表
            if self.activity_path.exists():  # 存在
                activity = json.loads(self.activity_path.read_text(encoding="utf-8"))  # 读取
        except Exception:  # 坏损
            activity = {}  # 按空
        entry = activity.get(key) or {}  # 该用户活动，按姓名匹配
        self._audit("", str(session.get("actor", "")), str(session.get("role", "")), "admin_view_user", "success", key)  # 留痕
        return ok({"name": key, "ask_count": int(entry.get("ask_count", 0)), "questions": list(entry.get("questions") or [])})  # 返回求助记录

    def logout(self, token):  # 退出登录（服务端无状态，仅校验有效性并清 Cookie）
        """
        入参：token（当前会话字符串）。
        出参：统一结构；data 含 actor（可能为空）。
        失败时的行为：token 无效时仍返回成功结构，由接口层清除 Cookie；不抛异常。
        """
        verified = self.verify(token)  # 校验当前会话
        actor = verified["data"]["actor"] if is_ok(verified) else ""  # 取出操作人
        if actor:  # 有效会话才留痕
            self._audit("", actor, verified["data"]["role"], "logout", "success")  # 退出留痕
        return ok({"actor": actor})  # 返回操作人（无效会话为空）

    def _ttl(self, remember):  # 会话有效期
        """
        入参：remember（是否延长）。
        出参：int，秒数。
        失败时的行为：配置缺失时用 8 小时默认值。
        """
        return self.ttl * 7 if remember else self.ttl  # 记住我延长 7 倍

    def _audit(self, phone, actor, role, action, result, reason=""):  # 登录审计，手机号脱敏
        """
        入参：phone（手机号）、actor（操作人）、role（岗位）、action（动作）、result（结果）、reason（原因）。
        出参：无。
        失败时的行为：审计写入失败静默吞掉，不影响登录主流程。
        """
        try:  # 审计失败不影响认证主流程
            audit = AuditTrail(self.config, self.store)  # 审计对象
            detail = (reason + " " + mask_phone(phone)).strip() if phone else reason  # 原因附脱敏手机号，不含明文
            audit.record(biz_id="AUTH", actor=actor or "unknown", role=role or "unknown", action=action, result=result, reason=detail or None)  # 写入统一审计链
        except Exception:  # 审计失败不阻断
            pass  # 静默：避免泄漏内部路径，登录流程优先

    @property
    def store(self):  # 复用的存储对象（审计写入）
        """
        入参：无。
        出参：Store 实例，进程内复用。
        失败时的行为：首次访问构造，配置非法由 abs_path 抛异常。
        """
        if not hasattr(self, "_store"):  # 首次访问
            from app.store import Store  # 延迟导入，避免与审计模块循环依赖
            self._store = Store(self.config)  # 构造存储
        return self._store  # 返回复用实例
