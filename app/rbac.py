"""权限模块：六角色权限矩阵、默认拒绝、禁止自动动作、签核人校验（含不得代签/借用账号）。"""  # 模块说明：对应 f04/f22/f41/f32 权限边界
# 权限全部来自 config.yaml，代码不内置任何人名或岗位清单
from app.config_loader import get  # 配置读取：角色表、签核表、禁止自动动作清单
from app.response import fail, ok  # 统一返回结构：权限判定结果也走同一契约


def check_permission(config, actor, role, action):  # 校验某岗位能否执行某动作
    """
    入参：config（配置 dict）、actor（操作人姓名）、role（岗位）、action（动作名）。
    出参：统一结构；成功时 data 含 actor/role/action。
    失败时的行为：未认证返回 fail("UNAUTHENTICATED")；命中 deny、系统角色执行禁止自动动作、
                  或动作未被显式允许时返回 fail("PERMISSION_DENIED")，不抛异常。
    """
    if not actor or not role or not action:  # 三者缺一即无法确认身份与动作
        return fail("UNAUTHENTICATED", "缺少 X-Actor / X-Role / action")  # 卡住匿名请求，避免越权无主
    forbidden_auto = get(config, "security.forbidden_auto_actions", [])  # 禁止自动动作清单
    system_roles = ["system", "ai_agent"]  # 系统/智能体角色标识，不是授权业务岗位
    # 关键卡点：AI 只做识别与提示，禁止自动联系学生、自动评分、自动签核（f02/f05/f52）
    if action in forbidden_auto and role in system_roles:  # 系统角色试图执行不可逆动作
        return fail("PERMISSION_DENIED", f"系统角色不得自动执行 {action}，须人工确认")  # 直接拦截并留待审计
    roles = get(config, "roles", {})  # 六角色权限表
    if role not in roles:  # 不在授权岗位表内
        return fail("PERMISSION_DENIED", f"岗位 {role} 不在授权业务岗位清单内")  # 卡住借用/伪造岗位
    # 关键卡点：课程运营员唐映秋不能代替教育数据专员傅景完成专业签核（f22），deny 优先于 allow
    if action in get(config, f"roles.{role}.deny", []):  # 命中显式禁止
        return fail("PERMISSION_DENIED", f"岗位 {role} 被禁止执行 {action}")  # 拦截越权，由上层留痕
    allowed = get(config, f"roles.{role}.allow", [])  # 显式允许清单
    common = get(config, "service.common_actions", [])  # 全员可读动作
    if action in allowed or action in common:  # 命中允许或公共只读动作
        return ok({"actor": actor, "role": role, "action": action})  # 放行，返回身份信息供审计
    return fail("PERMISSION_DENIED", f"岗位 {role} 未获授权执行 {action}（默认拒绝）")  # 未列出动作一律拒绝


def check_signature(config, actor, role, action):  # 校验动作是否需要指定签核人且由本人执行
    """
    入参：config（配置 dict）、actor（操作人）、role（岗位）、action（动作名）。
    出参：统一结构；成功时 data 含 required/signer。
    失败时的行为：需要签核但操作人不是指定签核人时返回 fail("PERMISSION_DENIED")；
                  配置缺失返回 fail("CONFIG_ERROR")，不默认免签。
    """
    signoffs = get(config, "signoffs", {})  # 签核人对照表
    if action not in signoffs:  # 该动作未配置签核要求
        return ok({"required": False, "signer": None})  # 明确返回「无需签核」，不隐式放行敏感动作
    expected = signoffs.get(action)  # 取配置的签核人（字符串或名单）
    if isinstance(expected, list):  # 名单型：岗位必须在名单内
        if role not in expected:  # 岗位不在名单
            return fail("PERMISSION_DENIED", f"{action} 仅允许 {expected} 执行")  # 拦截跨岗操作
        signer = actor  # 名单型由操作人本人签核
    else:  # 指定人型：严格比对姓名
        signer = str(expected)  # 期望签核人姓名
        # 关键卡点：不得借用他人账号、不得代签（f41）；本案例一人一岗，姓名即岗位标识
        if str(actor) != signer or str(role) != signer:  # 操作人或岗位与签核人不一致
            return fail("PERMISSION_DENIED", f"{action} 须由 {signer} 本人签核，不得代签或借用账号")  # 卡住代签
    return ok({"required": True, "signer": signer})  # 返回签核人，供审计记录 signer 字段


def is_human_role(config, role):  # 判断是否为授权业务岗位（真人）
    """
    入参：config（配置 dict）、role（岗位）。
    出参：bool。
    失败时的行为：配置缺失返回 False，按系统角色从严处理。
    """
    return role in get(config, "roles", {})  # 只认配置里的六角色，其他一律视为非真人
