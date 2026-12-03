"""审计模块：每次建议/改动/签核都留痕，可重建完整业务处理链，且不记录口令与敏感属性。"""  # 模块说明：对应 f45/f44 硬红线
# 只依赖标准库与本包内模块，不引入日志中间件
from app.config_loader import abs_path, get  # 配置读取：审计路径与配置版本均来自 config.yaml
from app.response import fail, ok  # 统一返回结构：校验结果也走同一契约
from app.security import mask_sensitive  # 脱敏函数：落盘前删除敏感属性与口令
from app.store import now_iso  # 时间戳生成：与事件日志使用同一时钟口径

REQUIRED_CHAIN_FIELDS = ["ts", "biz_id", "config_version", "actor", "role", "action", "fact_refs", "result"]  # 审计链必备字段，缺一即视为不可重建


class AuditTrail:  # 审计留痕对象，写日志与查链路
    """审计对象；构造时接收配置与 Store，审计文件路径来自 config.yaml。"""  # 类说明：不持有外部连接

    def __init__(self, config, store):  # 初始化审计依赖
        """
        入参：config（配置 dict）、store（Store 实例）。
        出参：无（构造 AuditTrail 实例）。
        失败时的行为：路径配置非法由 abs_path 抛 ConfigError，不降级为不记审计。
        """
        self.config = config  # 保存配置，取配置版本与敏感字段清单
        self.store = store  # 保存存储实例，复用 append-only 写入
        self.path = abs_path(config, "paths.audit_log")  # 审计日志文件路径

    def record(self, biz_id, actor, role, action, result, fact_refs=None, suggestion=None, human_changes=None, signer=None, reason=None):  # 写一条审计记录
        """
        入参：biz_id（业务编号）、actor（操作人）、role（岗位）、action（动作）、result（结果）、
              fact_refs（事实引用列表）、suggestion（建议内容）、human_changes（人工改动）、
              signer（签核人）、reason（触发原因，异常转人工必填）。
        出参：实际落盘的审计 dict。
        失败时的行为：必填参数为空抛 ValueError；写失败由 Store 抛 StoreError，绝不静默跳过留痕。
        """
        if not biz_id or not actor or not role or not action or not result:  # 必填字段决定链路能否重建
            raise ValueError("审计记录缺少 biz_id/actor/role/action/result")  # 抛错，避免写出半条证据
        entry = {"ts": now_iso(), "biz_id": str(biz_id), "config_version": get(self.config, "service.config_version"), "actor": str(actor), "role": str(role), "action": str(action), "fact_refs": list(fact_refs or []), "suggestion": suggestion, "human_changes": human_changes, "signer": signer, "reason": reason, "result": str(result)}  # 一次构造完整字段，缺项也保留 None 便于核查
        safe_entry = mask_sensitive(entry, self.config)  # 先脱敏再落盘：不记录账号口令或不必要个人信息（f45）
        return self.store.append_audit(safe_entry)  # 追加写，审计记录永不覆盖

    def chain(self, biz_id):  # 按业务编号取回完整处理链
        """
        入参：biz_id（业务编号）。
        出参：list[dict]，按写入顺序。
        失败时的行为：日志坏行由 StoreError 抛出，不返回残缺链路。
        """
        all_records = self.store.read_audit()  # 读取全部审计行
        return [item for item in all_records if str(item.get("biz_id")) == str(biz_id)]  # 按业务编号过滤，保持时序

    def verify_chain(self, biz_id):  # 校验某业务编号的处理链是否可重建
        """
        入参：biz_id（业务编号）。
        出参：统一结构；成功时 data 含 count 与 entries。
        失败时的行为：无记录返回 fail("CHAIN_NOT_FOUND")；字段缺失返回 fail("CHAIN_INCOMPLETE")。
        """
        entries = self.chain(biz_id)  # 取该业务编号的全部留痕
        if not entries:  # 没有任何记录说明链路不存在
            return fail("CHAIN_NOT_FOUND", f"业务编号 {biz_id} 无审计记录")  # 返回失败结构
        missing = [field for item in entries for field in REQUIRED_CHAIN_FIELDS if field not in item]  # 检查每条必备字段
        if missing:  # 有缺字段则链路不可重建
            return fail("CHAIN_INCOMPLETE", f"审计字段缺失: {sorted(set(missing))}")  # 返回失败结构，列出缺失项
        return ok({"biz_id": str(biz_id), "count": len(entries), "entries": entries})  # 返回完整链路
