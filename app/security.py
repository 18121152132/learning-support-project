"""安全审查模块：敏感属性拦截、行为证据校验、禁止定性评分、脏数据识别、停止条件映射。"""  # 模块说明：f40/f11/f31/f15/f33/f42 的确定性校验层
# 所有清单来自 config.yaml，模型输出与人工输入都必须过本层
from app.config_loader import get  # 配置读取：敏感字段、禁止输出、证据字段、停止条件
from app.response import fail, ok  # 统一返回结构：审查结果统一契约

CODE_TO_STOP = {"SENSITIVE_ATTRIBUTE": "sensitive_attribute_used", "NO_EVIDENCE": "no_behavior_evidence", "AUTO_SCORING_ATTEMPT": "auto_scoring_attempt", "VERSION_CONFLICT": "version_conflict", "SOURCE_UNAVAILABLE": "source_unavailable"}  # 错误码到停止条件的映射，命中即暂停试点


def _collect_keys(value):  # 递归收集 dict 中出现过的全部键名
    """
    入参：value（任意嵌套的 dict / list / 标量）。
    出参：set[str]，全部键名。
    失败时的行为：不抛异常；非容器类型返回空集合。
    """
    keys = set()  # 累积键名
    if isinstance(value, dict):  # 字典分支
        for key, item in value.items():  # 遍历键值对
            keys.add(str(key))  # 记录当前键
            keys |= _collect_keys(item)  # 递归合并子层键名
    elif isinstance(value, list):  # 列表分支
        for item in value:  # 遍历元素
            keys |= _collect_keys(item)  # 递归合并子层键名
    return keys  # 返回全部键名


def mask_sensitive(record, config):  # 脱敏：删除敏感属性与口令字段后返回新对象
    """
    入参：record（任意嵌套对象）、config（配置 dict）。
    出参：脱敏后的新对象，原对象不被修改。
    失败时的行为：配置缺失时按空名单处理（等价于只做结构复制），不抛异常。
    """
    banned = set(get(config, "security.sensitive_attributes", []) or [])  # 敏感字段清单，来自配置

    def _clean(value):  # 递归清理内部函数
        """
        入参：value（当前层级的值）。
        出参：清理后的值。
        失败时的行为：不抛异常；未知类型原样返回。
        """
        if isinstance(value, dict):  # 字典：按键名过滤
            return {key: _clean(item) for key, item in value.items() if str(key) not in banned}  # 命中黑名单的键整项丢弃
        if isinstance(value, list):  # 列表：逐项清理
            return [_clean(item) for item in value]  # 返回新列表
        return value  # 标量原样返回

    return _clean(record)  # 返回脱敏结果，供审计落盘前使用


def validate_quality(record, config):  # 数据质量校验：缺主编号/时间/版本的记录不进自动推荐样本
    """
    入参：record（业务记录 dict）、config（配置 dict）。
    出参：统一结构；通过时 data 含 biz_id。
    失败时的行为：缺字段或补交/撤回事件缺统一编号时返回 fail("DATA_QUALITY")，由上层送入人工修复队列。
    """
    if not isinstance(record, dict):  # 非字典记录无法校验字段
        return fail("DATA_QUALITY", "记录不是对象，送入人工修复队列")  # 拦截脏数据
    required = get(config, "security.quality_required_fields", []) or []  # 必备字段清单
    missing = [field for field in required if not record.get(field)]  # 找出缺失或空的字段
    if missing:  # 有缺项
        return fail("DATA_QUALITY", f"字段缺失: {missing}，不进入自动推荐样本")  # 卡在质量校验（f33）
    dirty_types = get(config, "security.dirty_event_types", []) or []  # 已知脏数据类型
    if record.get("event_type") in dirty_types:  # 补交/撤回事件缺统一编号，一律不进自动推荐样本（f31/f33）
        return fail("DATA_QUALITY", "作业补交/撤回事件不进入自动推荐样本，送入人工修复队列")  # 卡住脏样本
    return ok({"biz_id": record.get("biz_id"), "clean": True})  # 通过校验，可进入识别环节


def review_suggestion(suggestion, config):  # 建议安全审查：证据、敏感属性、禁止输出、不覆盖原记录
    """
    入参：suggestion（建议 dict，含 fact_refs 与可选字段）、config（配置 dict）。
    出参：统一结构；通过时 data 含 fact_ref_count。
    失败时的行为：命中任一红线返回对应 fail 错误码，由上层映射停止条件并拦截，不修改任何原记录。
    """
    if not isinstance(suggestion, dict):  # 建议必须是结构化对象
        return fail("NO_EVIDENCE", "建议不是结构化对象，无法核对行为证据")  # 拒绝自由文本建议
    keys = _collect_keys(suggestion)  # 收集全部键名，用于黑名单比对
    banned_outputs = set(get(config, "security.banned_outputs", []) or [])  # 禁止输出的定性/评分字段
    hit_outputs = sorted(keys & banned_outputs)  # 命中的禁止输出字段
    # 关键卡点：禁止自动给学生定性、评分、成绩或纪律处分（f05/f32/f52），模型输出也必须过这一关
    if hit_outputs:  # 出现评分或标签字段
        return fail("AUTO_SCORING_ATTEMPT", f"建议含禁止字段 {hit_outputs}，不得自动定性或评分")  # 拦截并触发停止条件
    sensitive = set(get(config, "security.sensitive_attributes", []) or [])  # 敏感属性清单
    hit_sensitive = sorted(keys & sensitive)  # 命中的敏感属性
    # 关键卡点：不依据个人敏感属性判断学生能力（f40），出现即拦截，不用模型置信度替代合规判断
    if hit_sensitive:  # 使用敏感属性
        return fail("SENSITIVE_ATTRIBUTE", f"建议引用敏感属性 {hit_sensitive}，属停止条件")  # 拦截并触发停止条件
    if suggestion.get("mode") == "overwrite":  # 试图覆盖原始业务记录
        return fail("OVERWRITE_FORBIDDEN", "错误结果严禁覆盖原始记录，只能追加建议事件（f15）")  # 卡住覆盖型写入
    if get(config, "security.require_behavior_evidence", True):  # 是否强制行为证据
        refs = suggestion.get("fact_refs") or []  # 取事实引用列表
        evidence_fields = get(config, "security.evidence_fields", []) or []  # 证据必备字段
        if not refs:  # 完全没有事实引用
            return fail("NO_EVIDENCE", "建议未附实际行为证据（f40）")  # 拦截并触发停止条件
        for ref in refs:  # 逐条核对证据字段
            if not isinstance(ref, dict) or any(not ref.get(field) for field in evidence_fields):  # 证据字段不齐
                return fail("NO_EVIDENCE", f"事实引用缺少 {evidence_fields} 中的字段")  # 拦截不完整证据
    return ok({"fact_ref_count": len(suggestion.get("fact_refs") or []), "allowed": True})  # 审查通过，仅表示可进入人工确认


def stop_condition_of(code, config):  # 把审查错误码映射为试点停止条件
    """
    入参：code（错误码字符串）、config（配置 dict）。
    出参：停止条件名字符串或 None。
    失败时的行为：未配置该停止条件时返回 None，不暂停试点。
    """
    configured = get(config, "security.stop_conditions", []) or []  # 已配置的停止条件清单
    candidate = CODE_TO_STOP.get(code)  # 查映射表
    return candidate if candidate in configured else None  # 只对配置中的条件生效，避免误暂停


def detect_version_conflict(records, config):  # 检测业务规则版本冲突
    """
    入参：records（业务记录列表）、config（配置 dict）。
    出参：统一结构；data 含 conflict 与 versions。
    失败时的行为：records 非列表时按空列表处理，返回 conflict=False。
    """
    versions = {str(item.get("current_version")) for item in (records if isinstance(records, list) else []) if isinstance(item, dict) and item.get("current_version")}  # 收集出现过的版本号
    known = set(get(config, "security.rule_versions", []) or [])  # 已知规则版本
    conflict = len(versions & known) > 1  # 同批记录出现两个已知版本即视为冲突
    return ok({"conflict": conflict, "versions": sorted(versions & known)})  # 只上报，不自行合并（f24）


def assert_not_automatic(action, role, config):  # 显式拦截系统角色执行不可逆动作
    """
    入参：action（动作名）、role（岗位）、config（配置 dict）。
    出参：统一结构；允许时 ok，命中禁止自动动作且为系统角色时 fail("AUTOMATIC_ACTION_FORBIDDEN")。
    失败时的行为：配置缺失按空清单处理，返回 ok；不抛异常。
    """
    forbidden = get(config, "security.forbidden_auto_actions", []) or []  # 禁止自动动作清单
    # 关键卡点：AI 只做识别与提示，任何对外触达、评分、签核都必须由具名真人完成（f02/f41）
    if action in forbidden and role in ("system", "ai_agent"):  # 系统角色请求不可逆动作
        return fail("AUTOMATIC_ACTION_FORBIDDEN", f"{action} 不得由系统自动执行")  # 拦截，等待人工升级
    return ok({"action": action, "role": role})  # 放行真人动作，后续仍要过权限与签核校验
