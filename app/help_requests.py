"""用户求助模块：保存用户主动提交的求助内容，按账户归属隔离，管理员可查看全部。"""  # 模块说明：只依赖标准库与本包模块，不引入任何新框架
import json  # 求助记录文件读写
import secrets  # 求助编号随机后缀
import threading  # 进程内写入互斥，避免并发提交相互覆盖
from datetime import datetime  # 求助时间
from pathlib import Path  # 求助记录路径

from app.config_loader import get  # 路径来自 config.yaml
from app.response import fail, is_ok, ok  # 统一返回结构

_LOCK = threading.Lock()  # 同一进程内串行化写入，保证多条求助都保留
_STATUSES = ("待回复", "处理中", "已回复", "已关闭")  # 人工可推进的状态流转


class HelpRequestService:  # 求助服务对象，所有公开方法返回统一结构
    """求助服务；内容落盘到 state 文件，不在会话或前端回传完整手机号。"""  # 类说明：归属用账户标识，绝不落明文手机号

    def __init__(self, config):  # 初始化依赖
        """
        入参：config（配置 dict）。
        出参：无（构造 HelpRequestService 实例）。
        失败时的行为：路径配置非法由 pathlib 抛异常，由接口层收口。
        """
        self.path = Path(__file__).resolve().parent.parent / str(get(config, "paths.help_requests_store", "data/state/help_requests.json"))  # 求助记录路径来自配置

    def _load(self):  # 读取全部求助记录
        """
        入参：无。
        出参：统一结构；成功时 data 含 requests（记录列表）。
        失败时的行为：文件缺失返回空列表；坏 JSON 返回 HELP_STORE_INVALID，不猜测内容。
        """
        if not self.path.exists():  # 首次使用，文件尚未创建
            return ok({"requests": []})  # 按空列表处理
        try:  # 捕获读盘与解析异常
            raw = json.loads(self.path.read_text(encoding="utf-8"))  # 读取求助记录
            requests = raw.get("requests") if isinstance(raw, dict) else raw  # 兼容包裹结构与裸列表
            if not isinstance(requests, list):  # 结构校验
                return fail("HELP_STORE_INVALID", "求助记录格式异常")  # 拒绝半成品
            return ok({"requests": requests})  # 返回记录列表
        except Exception as exc:  # 坏 JSON 或路径异常
            return fail("HELP_STORE_INVALID", f"{type(exc).__name__}: {exc}")  # 不泄漏完整内容

    def _save(self, requests):  # 原子写入求助记录
        """
        入参：requests（完整记录列表）。
        出参：统一结构；成功时 data 含 total。
        失败时的行为：写失败返回 HELP_STORE_WRITE_FAILED，原文件保持不变。
        """
        try:  # 捕获写盘异常
            payload = {"version": "help-v1", "requests": requests}  # 完整内容
            tmp = self.path.with_suffix(".json.tmp")  # 临时文件
            tmp.parent.mkdir(parents=True, exist_ok=True)  # 确保目录存在
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")  # 先写临时文件
            tmp.replace(self.path)  # 原子替换
            return ok({"total": len(requests)})  # 返回记录数
        except Exception as exc:  # 写失败
            return fail("HELP_STORE_WRITE_FAILED", f"{type(exc).__name__}: {exc}")  # 不破坏原文件

    def _session_key(self, session):  # 从会话取账户标识
        """
        入参：session（verify 成功后的统一结构 data）。
        出参：str，账户标识；缺失返回空串。
        失败时的行为：不抛异常，空标识由调用方按未登录处理。
        """
        return str((session or {}).get("account_key") or "")  # 账户标识来自签名会话

    def submit(self, session, content, category=""):  # 用户提交求助
        """
        入参：session（登录会话）、content（求助内容）、category（求助类型）。
        出参：统一结构；成功 data 含 id/status/created_at/content。
        失败时的行为：未登录、内容过短或过长、写盘失败均返回对应失败结构；求助内容完整落盘。
        """
        key = self._session_key(session)  # 取账户标识
        if not key:  # 无有效会话
            return fail("UNAUTHENTICATED", "请先登录后再提交求助")  # 统一失败
        text = str(content or "").strip()  # 去首尾空白
        if len(text) < 2:  # 内容太短
            return fail("HELP_CONTENT_REQUIRED", "请填写求助内容（至少 2 个字）")  # 明确提示
        if len(text) > 1000:  # 内容过长
            return fail("HELP_CONTENT_TOO_LONG", "求助内容请控制在 1000 字以内")  # 防止滥用
        with _LOCK:  # 进程内串行化，避免并发覆盖
            loaded = self._load()  # 读取现有记录
            if not is_ok(loaded):  # 记录异常
                return loaded  # 透传失败
            requests = loaded["data"]["requests"]  # 记录列表
            now = datetime.now().isoformat(timespec="seconds")  # 当前时间
            item = {  # 单条求助记录，不含完整手机号与密码
                "id": "H" + datetime.now().strftime("%Y%m%d%H%M%S") + secrets.token_hex(2).upper(),  # 展示用编号
                "account_key": key,  # 账户归属标识，不对外展示
                "actor": str((session or {}).get("actor") or ""),  # 提交人姓名，便于管理员识别
                "category": str(category or "").strip() or "学习辅导",  # 求助类型缺省
                "content": text,  # 用户原始内容完整保存
                "status": "待回复",  # 初始状态
                "created_at": now,  # 提交时间
                "updated_at": now,  # 最近变更时间
            }  # 记录组装完成
            requests.append(item)  # 追加到末尾，保持提交顺序
            written = self._save(requests)  # 原子落盘
            if not is_ok(written):  # 写失败
                return written  # 透传失败
        return ok({"id": item["id"], "status": item["status"], "created_at": item["created_at"], "content": item["content"]})  # 回传用户可见字段

    def my_requests(self, session):  # 当前用户查看自己的求助
        """
        入参：session（登录会话）。
        出参：统一结构；data 含 items（完整求助内容与状态）、total。
        失败时的行为：未登录或记录损坏返回对应失败结构；绝不返回他人内容。
        """
        key = self._session_key(session)  # 取账户标识
        if not key:  # 无有效会话
            return fail("UNAUTHENTICATED", "请先登录")  # 统一失败
        loaded = self._load()  # 读取记录
        if not is_ok(loaded):  # 记录异常
            return loaded  # 透传
        rows = [r for r in loaded["data"]["requests"] if str(r.get("account_key") or "") == key]  # 严格按账户隔离
        rows = list(reversed(rows))  # 最近提交排在最前
        items = [self._public(r) for r in rows]  # 过滤内部字段
        return ok({"items": items, "total": len(items)})  # 返回本人求助

    def admin_requests(self, session, name=None):  # 管理员查看全部或指定用户求助
        """
        入参：session（登录会话）、name（可选姓名过滤）。
        出参：统一结构；data 含 items（含提交人姓名）、total。
        失败时的行为：非管理员返回 FORBIDDEN；记录损坏返回 HELP_STORE_INVALID；不返回账户标识。
        """
        if str((session or {}).get("user_type") or "") != "admin":  # 仅管理员
            return fail("FORBIDDEN", "仅管理员可查看全部求助")  # 统一拒绝
        loaded = self._load()  # 读取记录
        if not is_ok(loaded):  # 记录异常
            return loaded  # 透传
        target = str(name or "").strip()  # 可选姓名过滤
        rows = loaded["data"]["requests"]  # 全部记录
        if target:  # 指定用户
            rows = [r for r in rows if str(r.get("actor") or "") == target]  # 按提交人姓名过滤
        rows = list(reversed(rows))  # 最近提交排在最前
        items = [self._public(r, include_actor=True) for r in rows]  # 过滤内部字段
        return ok({"items": items, "total": len(items)})  # 返回管理员可见求助

    def reply(self, session, request_id, content, status="已回复"):  # 工作人员人工处理求助
        """
        入参：session（管理员会话）、request_id（求助编号）、content（回复内容）、status（目标状态）。
        出参：统一结构；成功 data 含 id/status/reply/updated_at。
        失败时的行为：非管理员、编号不存在、状态非法、缺回复内容或写盘失败均返回对应失败结构；
                      处理动作由工作人员人工发起，系统不自动联系学生、不自动推进状态。
        """
        if str((session or {}).get("user_type") or "") != "admin":  # 仅工作人员端
            return fail("FORBIDDEN", "仅工作人员可处理求助")
        rid = str(request_id or "").strip()  # 求助编号
        if not rid:  # 缺编号
            return fail("INVALID_REQUEST", "请指定求助编号")
        text = str(content or "").strip()  # 回复内容
        target = str(status or "已回复").strip()  # 目标状态
        if target not in _STATUSES:  # 状态白名单
            return fail("HELP_BAD_STATUS", "处理状态无效")
        if target in ("已回复", "已关闭") and len(text) < 2:  # 结论类动作必须写明回复
            return fail("HELP_REPLY_REQUIRED", "请填写回复内容（至少 2 个字）")
        if len(text) > 1000:  # 防滥用
            return fail("HELP_REPLY_TOO_LONG", "回复内容请控制在 1000 字以内")
        with _LOCK:  # 串行化写入
            loaded = self._load()  # 读取现有记录
            if not is_ok(loaded):  # 记录异常
                return loaded  # 透传失败
            rows = loaded["data"]["requests"]  # 记录列表
            item = next((r for r in rows if str(r.get("id") or "") == rid), None)  # 精确匹配编号
            if not item:  # 不存在
                return fail("HELP_NOT_FOUND", "没有找到这条求助记录")
            if str(item.get("status") or "") == "已关闭":  # 已关闭不可再改
                return fail("HELP_CLOSED", "该求助已关闭，如需继续请让用户重新提交")
            now = datetime.now().isoformat(timespec="seconds")  # 处理时间
            item["status"] = target  # 人工推进状态
            if text:  # 有回复内容才写入回复字段
                item["reply"] = text  # 工作人员回复
                item["replied_at"] = now  # 回复时间
                item["handler"] = str((session or {}).get("actor") or "工作人员")  # 处理人
            item["updated_at"] = now  # 最近变更
            written = self._save(rows)  # 原子落盘
            if not is_ok(written):  # 写失败
                return written  # 透传失败
        return ok({"id": rid, "status": target, "reply": str(item.get("reply") or ""), "updated_at": now})

    def _public(self, item, include_actor=False):  # 过滤对外字段
        """
        入参：item（内部求助记录）、include_actor（是否包含提交人姓名）。
        出参：dict，用户可见字段。
        失败时的行为：字段缺失时回退为空串，不抛异常。
        """
        result = {  # 对外字段：不暴露 account_key 等内部标识
            "id": str(item.get("id") or ""),  # 求助编号
            "category": str(item.get("category") or ""),  # 求助类型
            "content": str(item.get("content") or ""),  # 完整求助内容
            "status": str(item.get("status") or "待回复"),  # 处理状态（可由工作人员推进）
            "reply": str(item.get("reply") or ""),  # 工作人员回复，提交者可见
            "replied_at": str(item.get("replied_at") or ""),  # 回复时间
            "handler": str(item.get("handler") or ""),  # 处理人（工作人员）
            "created_at": str(item.get("created_at") or ""),  # 提交时间
            "updated_at": str(item.get("updated_at") or ""),  # 更新时间
        }  # 对外字段组装完成
        if include_actor:  # 管理员视图才带姓名
            result["name"] = str(item.get("actor") or "")  # 提交人姓名
        return result  # 返回可序列化字段
