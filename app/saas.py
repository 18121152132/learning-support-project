"""SaaS 权限模块：多租户 + 平台管理员 + 分层用户，租户隔离与管理动作均来自 config.yaml。"""  # 模块说明：④ 知识库之外的权限升级；业务红线仍由 rbac/security 控制，本层只加租户与管理维度
import json  # SaaS 状态序列化
from app.config_loader import abs_path, get  # 路径与分层配置只从配置读取
from app.response import fail, ok  # 统一返回结构
from app.store import now_iso  # 时间戳


def load_state(config):  # 读取 SaaS 状态，缺省时由配置初始化
    """
    入参：config（配置 dict）。
    出参：统一结构；data 含 state（tenants/users/audit）。
    失败时的行为：坏 JSON 返回 fail("SAAS_STATE_INVALID")；文件不存在时按配置初始化并返回，不抛异常。
    """
    try:  # 捕获读取/解析异常
        path = abs_path(config, "paths.saas_store")  # 状态路径只来自配置
        if path.exists():  # 已有状态
            state = json.loads(path.read_text(encoding="utf-8"))  # 读取
            if not isinstance(state, dict) or "tenants" not in state or "users" not in state:  # 结构校验
                return fail("SAAS_STATE_INVALID", "SaaS 状态缺少 tenants/users")  # 拒绝半成品
            return ok({"state": state})  # 返回已有状态
        # 缺省：由配置初始化，配置即初始事实来源
        tenants = {key: dict(value) for key, value in get(config, "saas.tenants", {}).items()}  # 复制租户表
        users = {key: dict(value) for key, value in get(config, "saas.users", {}).items()}  # 复制用户表
        state = {"tenants": tenants, "users": users, "audit": [], "initialized_at": now_iso()}  # 初始状态
        return ok({"state": state})  # 返回初始化状态
    except Exception as exc:  # 坏 JSON 或路径异常
        return fail("SAAS_STATE_INVALID", f"{type(exc).__name__}: {exc}")  # 不猜语义


def save_state(config, state):  # 原子写入 SaaS 状态
    """
    入参：config（配置 dict）、state（状态 dict）。
    出参：统一结构；data 含 path。
    失败时的行为：路径非法或磁盘不可写返回 fail("SAAS_STATE_WRITE_FAILED")，不破坏原状态。
    """
    try:  # 捕获 IO 异常
        path = abs_path(config, "paths.saas_store")  # 路径只来自配置
        path.parent.mkdir(parents=True, exist_ok=True)  # 建目录
        tmp = path.with_suffix(".json.tmp")  # 临时文件
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")  # 先写临时
        tmp.replace(path)  # 原子替换
        return ok({"path": str(path)})  # 返回路径
    except Exception as exc:  # 写入失败
        return fail("SAAS_STATE_WRITE_FAILED", f"{type(exc).__name__}: {exc}")  # 原状态不变


def resolve_user(config, actor):  # 解析操作人的租户与层级
    """
    入参：config（配置 dict）、actor（操作人姓名）。
    出参：统一结构；data 含 actor/tenant/tier/rank。
    失败时的行为：用户不在授权目录返回 fail("SAAS_USER_UNKNOWN")；层级非法返回 fail("SAAS_TIER_INVALID")。
    """
    loaded = load_state(config)  # 读取状态
    if not loaded["ok"]:  # 状态异常
        return loaded  # 透传
    user = loaded["data"]["state"]["users"].get(str(actor))  # 查用户
    if not user:  # 未登记用户
        return fail("SAAS_USER_UNKNOWN", f"用户 {actor} 不在 SaaS 授权目录")  # 卡住未登记身份
    tier = str(user.get("tier", ""))  # 层级名
    tiers = list(get(config, "saas.user_tiers", []))  # 层级清单来自配置
    if tier not in tiers:  # 层级非法
        return fail("SAAS_TIER_INVALID", f"层级 {tier} 不在配置清单内")  # 拒绝越权层级
    ranks = list(get(config, "saas.tier_rank", []))  # 层级权重来自配置
    rank = int(ranks[tiers.index(tier)]) if len(ranks) == len(tiers) else 0  # 权重对齐，缺省为最低
    return ok({"actor": str(actor), "tenant": str(user.get("tenant", "")), "tier": tier, "rank": rank})  # 返回身份上下文


def can_cross_tenant(config, actor):  # 判断操作人是否可跨租户
    """
    入参：config（配置 dict）、actor（操作人）。
    出参：bool；仅 super_admin 或平台管理员可跨租户。
    失败时的行为：解析失败返回 False，按最小权限处理。
    """
    resolved = resolve_user(config, actor)  # 解析身份
    if not resolved["ok"]:  # 解析失败
        return False  # 最小权限
    data = resolved["data"]  # 身份数据
    return data["tier"] == "super_admin" or data["actor"] == str(get(config, "saas.platform_admin", ""))  # 超级管理员或平台管理员


def check_saas_access(config, actor, action, target_tenant=None, target_actor=None):  # SaaS 管理动作门禁
    """
    入参：config（配置 dict）、actor（操作人）、action（管理动作）、target_tenant（目标租户，可选）、target_actor（目标用户，可选）。
    出参：统一结构；成功时 data 含 actor/tenant/tier/rank。
    失败时的行为：未启用、未登记用户、动作未授权、跨租户或分层不足时返回对应 fail 结构，不抛异常。
    """
    if not bool(get(config, "saas.enabled", False)):  # 未启用
        return fail("SAAS_DISABLED", "SaaS 权限未启用")  # 明确状态
    resolved = resolve_user(config, actor)  # 解析身份
    if not resolved["ok"]:  # 未登记
        return resolved  # 透传
    me = resolved["data"]  # 身份数据
    if action not in list(get(config, "saas.admin_actions", [])):  # 非管理动作
        return fail("SAAS_ACTION_DENIED", f"动作 {action} 不是 SaaS 管理动作")  # 默认拒绝
    # 关键卡点：租户隔离——非超级管理员只能操作本租户，跨租户访问是越权，必须拦截（对应 f30 多系统权限独立）
    if target_tenant and target_tenant != me["tenant"] and not can_cross_tenant(config, actor):  # 跨租户
        return fail("SAAS_TENANT_DENIED", f"用户 {actor} 无权跨租户访问 {target_tenant}")  # 拦截
    # 关键卡点：分层管理——只能管理层级低于自己的用户，禁止提升他人超过自己或操作同级/上级（最小权限）
    if target_actor and target_actor != me["actor"]:  # 目标是他人
        target = resolve_user(config, target_actor)  # 解析目标
        if not target["ok"]:  # 目标不存在
            return target  # 透传
        if target["data"]["tenant"] != me["tenant"] and not can_cross_tenant(config, actor):  # 目标跨租户
            return fail("SAAS_TENANT_DENIED", f"目标用户 {target_actor} 不在本租户")  # 拦截
        if target["data"]["rank"] >= me["rank"]:  # 目标层级不低于自己
            return fail("SAAS_HIERARCHY_DENIED", f"层级 {me['tier']} 不能管理 {target['data']['tier']}")  # 拦截
    return ok({"actor": me["actor"], "tenant": me["tenant"], "tier": me["tier"], "rank": me["rank"]})  # 放行


def list_tenants(config, actor):  # 列出可见租户
    """
    入参：config（配置 dict）、actor（操作人）。
    出参：统一结构；data 含 tenants（可见列表）、cross_tenant。
    失败时的行为：身份未授权返回失败结构；非跨租户用户只见本租户，不抛异常。
    """
    resolved = resolve_user(config, actor)  # 解析身份
    if not resolved["ok"]:  # 未授权
        return resolved  # 透传
    loaded = load_state(config)  # 读取状态
    if not loaded["ok"]:  # 状态异常
        return loaded  # 透传
    cross = can_cross_tenant(config, actor)  # 是否可跨租户
    me = resolved["data"]  # 身份数据
    tenants = loaded["data"]["state"]["tenants"]  # 全部租户
    if cross:  # 可跨租户
        visible = [{"tenant": key, **value} for key, value in tenants.items()]  # 全部可见
    else:  # 仅本租户
        visible = [{"tenant": me["tenant"], **tenants.get(me["tenant"], {})}] if me["tenant"] in tenants else []  # 只列本租户
    return ok({"tenants": visible, "cross_tenant": cross})  # 返回列表


def list_users(config, actor, tenant=None):  # 列出可见用户（脱敏，不含凭据）
    """
    入参：config（配置 dict）、actor（操作人）、tenant（可选租户过滤）。
    出参：统一结构；data 含 users（脱敏列表）。
    失败时的行为：身份未授权或跨租户被拒返回失败结构；列表不含任何密钥/口令字段。
    """
    gate = check_saas_access(config, actor, "user.list", target_tenant=tenant)  # 走 SaaS 门禁
    if not gate["ok"]:  # 未通过
        return gate  # 透传
    loaded = load_state(config)  # 读取状态
    if not loaded["ok"]:  # 状态异常
        return loaded  # 透传
    users = loaded["data"]["state"]["users"]  # 全部用户
    rows = []  # 累积脱敏结果
    for name, info in users.items():  # 逐用户
        if tenant and info.get("tenant") != tenant:  # 租户过滤
            continue  # 跳过
        rows.append({"actor": name, "tenant": info.get("tenant"), "tier": info.get("tier")})  # 只返回非敏感字段
    return ok({"users": rows, "count": len(rows)})  # 返回列表


def assign_user(config, actor, target_actor, tenant, tier):  # 分配/调整用户租户与层级
    """
    入参：config（配置 dict）、actor（操作人）、target_actor（目标用户）、tenant（目标租户）、tier（目标层级）。
    出参：统一结构；data 含 user。
    失败时的行为：租户/层级非法、门禁未过、目标层级不低于自己或状态写入失败时返回对应 fail 结构。
    """
    gate = check_saas_access(config, actor, "user.assign", target_tenant=tenant, target_actor=target_actor)  # 走门禁，含租户与分层校验
    if not gate["ok"]:  # 未通过
        return gate  # 透传
    tiers = list(get(config, "saas.user_tiers", []))  # 层级清单
    if tier not in tiers:  # 层级非法
        return fail("SAAS_TIER_INVALID", f"层级 {tier} 非法")  # 拒绝
    loaded = load_state(config)  # 读取状态
    if not loaded["ok"]:  # 状态异常
        return loaded  # 透传
    state = loaded["data"]["state"]  # 状态本体
    if tenant not in state["tenants"]:  # 租户不存在
        return fail("SAAS_TENANT_UNKNOWN", f"租户 {tenant} 不存在")  # 拒绝
    my_rank = int(gate["data"]["rank"])  # 操作人层级权重
    ranks = list(get(config, "saas.tier_rank", []))  # 权重表
    target_rank = int(ranks[tiers.index(tier)]) if len(ranks) == len(tiers) else 0  # 目标层级权重
    # 关键卡点：禁止把自己或他人提升到高于操作人的层级，防止提权绕过分层（最小权限）
    if target_rank >= my_rank:  # 提权或同级
        return fail("SAAS_HIERARCHY_DENIED", f"不得分配层级 {tier}（不低于操作人层级）")  # 拦截
    state["users"][str(target_actor)] = {"tenant": tenant, "tier": tier}  # 写入目标用户
    state.setdefault("audit", []).append({"at": now_iso(), "actor": actor, "action": "user.assign", "target": target_actor, "tenant": tenant, "tier": tier})  # 管理动作留痕
    written = save_state(config, state)  # 落盘
    if not written["ok"]:  # 写入失败
        return written  # 透传
    return ok({"user": {"actor": target_actor, "tenant": tenant, "tier": tier}})  # 返回结果


def remove_user(config, actor, target_actor):  # 移除用户
    """
    入参：config（配置 dict）、actor（操作人）、target_actor（目标用户）。
    出参：统一结构；data 含 removed。
    失败时的行为：门禁未过、目标不存在、写入失败或试图移除平台管理员时返回对应 fail 结构。
    """
    target = resolve_user(config, target_actor)  # 解析目标
    if not target["ok"]:  # 目标不存在
        return target  # 透传
    gate = check_saas_access(config, actor, "user.remove", target_tenant=target["data"]["tenant"], target_actor=target_actor)  # 走门禁
    if not gate["ok"]:  # 未通过
        return gate  # 透传
    # 关键卡点：平台管理员不可被移除，避免系统失管；自有账号也不可移除
    if str(target_actor) == str(get(config, "saas.platform_admin", "")):  # 平台管理员
        return fail("SAAS_PROTECTED", "平台管理员不可移除")  # 拦截
    loaded = load_state(config)  # 读取状态
    if not loaded["ok"]:  # 状态异常
        return loaded  # 透传
    state = loaded["data"]["state"]  # 状态本体
    state["users"].pop(str(target_actor), None)  # 移除用户
    state.setdefault("audit", []).append({"at": now_iso(), "actor": actor, "action": "user.remove", "target": target_actor})  # 留痕
    written = save_state(config, state)  # 落盘
    if not written["ok"]:  # 写入失败
        return written  # 透传
    return ok({"removed": str(target_actor)})  # 返回结果


def change_tier(config, actor, target_actor, tier):  # 仅调整用户层级
    """
    入参：config（配置 dict）、actor（操作人）、target_actor（目标用户）、tier（新层级）。
    出参：统一结构；data 含 user。
    失败时的行为：门禁未过、层级非法、写入失败时返回对应 fail 结构。
    """
    target = resolve_user(config, target_actor)  # 解析目标
    if not target["ok"]:  # 目标不存在
        return target  # 透传
    gate = check_saas_access(config, actor, "user.tier_change", target_tenant=target["data"]["tenant"], target_actor=target_actor)  # 走门禁
    if not gate["ok"]:  # 未通过
        return gate  # 透传
    tiers = list(get(config, "saas.user_tiers", []))  # 层级清单
    if tier not in tiers:  # 层级非法
        return fail("SAAS_TIER_INVALID", f"层级 {tier} 非法")  # 拒绝
    ranks = list(get(config, "saas.tier_rank", []))  # 权重表
    target_rank = int(ranks[tiers.index(tier)]) if len(ranks) == len(tiers) else 0  # 目标权重
    if target_rank >= int(gate["data"]["rank"]):  # 提权或同级
        return fail("SAAS_HIERARCHY_DENIED", f"不得设置层级 {tier}（不低于操作人层级）")  # 拦截
    loaded = load_state(config)  # 读取状态
    if not loaded["ok"]:  # 状态异常
        return loaded  # 透传
    state = loaded["data"]["state"]  # 状态本体
    state["users"][str(target_actor)]["tier"] = tier  # 调整层级
    state.setdefault("audit", []).append({"at": now_iso(), "actor": actor, "action": "user.tier_change", "target": target_actor, "tier": tier})  # 留痕
    written = save_state(config, state)  # 落盘
    if not written["ok"]:  # 写入失败
        return written  # 透传
    return ok({"user": {"actor": target_actor, "tenant": state["users"][str(target_actor)]["tenant"], "tier": tier}})  # 返回结果


def assert_tenant_scope(config, actor, target_tenant):  # 业务动作的租户隔离校验（供编排层调用）
    """
    入参：config（配置 dict）、actor（操作人）、target_tenant（业务数据所属租户）。
    出参：统一结构；成功时 data 含 tenant。
    失败时的行为：未启用时直接放行；身份未授权或跨租户访问返回对应 fail 结构，不改业务状态。
    """
    if not bool(get(config, "saas.enabled", False)):  # 未启用
        return ok({"tenant": target_tenant})  # 放行
    resolved = resolve_user(config, actor)  # 解析身份
    if not resolved["ok"]:  # 未登记
        return resolved  # 透传，卡住未授权身份
    me = resolved["data"]  # 身份数据
    # 关键卡点：业务数据只能由本租户用户处理，跨租户必须超级管理员，且仍要过原 rbac 六角色门禁
    if target_tenant and target_tenant != me["tenant"] and not can_cross_tenant(config, actor):  # 跨租户业务数据
        return fail("SAAS_TENANT_DENIED", f"用户 {actor} 无权处理租户 {target_tenant} 的业务数据")  # 拦截
    return ok({"tenant": target_tenant})  # 放行
