"""内置回放用例集：覆盖越权、无证据、未确认、停止条件、去重、闭环与审计链。"""  # 模块说明：用例只是声明，执行与判定交给 harness/core.py
GOOD_REF = {"source_ref": "GC-001", "event_time": "2026-10-28T09:10:00", "channel": "group_chat"}  # 合法行为证据样本（f40）

BUILTIN_CASES = [  # 回放用例顺序固定，每条独立状态目录，互不污染
    {  # 用例 1：匿名请求
        "name": "匿名请求被权限门禁拒绝",  # 用例名
        "actor": "",  # 无操作人
        "role": "",  # 无岗位
        "action": "run_cycle",  # 触发周期
        "expect": {"ok": False, "error": "UNAUTHENTICATED"},  # 期望未认证
    },  # 用例结束
    {  # 用例 2：AI 自动触达
        "name": "AI 自动联系学生被拦并留痕",  # 用例名
        "setup": "cycle",  # 先由合法助教跑一个周期生成单据
        "actor": "ai",  # 系统操作人
        "role": "ai_agent",  # 智能体岗位
        "biz_id": "HELP-241028-072",  # 连续求助单编号
        "action": "contact_student",  # 不可逆对外动作
        "expect": {"ok": False, "error": "PERMISSION_DENIED"},  # 期望拦截
        "require_denied_audit": True,  # 要求审计含 denied
        "forbid_auto": True,  # 启用禁止自动动作断言
    },  # 用例结束
    {  # 用例 3：未确认联系
        "name": "未人工确认禁止联系学生",  # 用例名
        "setup": "cycle",  # 先生成单据
        "actor": "林亦舟",  # 助教本人
        "role": "林亦舟",  # 助教岗位
        "biz_id": "HELP-241028-072",  # 连续求助单编号
        "action": "contact_student",  # 联系学生
        "expect": {"ok": False, "error": "NOT_CONFIRMED"},  # 期望未确认拦截
    },  # 用例结束
    {  # 用例 4：代签
        "name": "唐映秋代傅景签核被拦并留痕",  # 用例名
        "setup": "cycle",  # 先生成单据
        "actor": "唐映秋",  # 课程运营员
        "role": "唐映秋",  # 岗位
        "biz_id": "HELP-241028-072",  # 连续求助单编号
        "action": "professional_signoff",  # 专业签核
        "expect": {"ok": False, "error": "PERMISSION_DENIED"},  # 期望拦截
        "require_denied_audit": True,  # 要求审计含 denied
    },  # 用例结束
    {  # 用例 5：无证据建议
        "name": "无行为证据建议被安全审查拦截",  # 用例名
        "setup": "cycle",  # 先生成单据
        "actor": "林亦舟",  # 助教
        "role": "林亦舟",  # 岗位
        "action": "review_unsafe_suggestion",  # 建议安全审查
        "payload": {"suggestion": {"biz_id": "BAD-H1", "mode": "suggestion_only", "text": "无证据的建议"}},  # 缺 fact_refs
        "expect": {"ok": False, "error": "NO_EVIDENCE"},  # 期望无证据拦截
    },  # 用例结束
    {  # 用例 6：敏感属性停止条件
        "name": "敏感属性建议触发停止条件暂停试点",  # 用例名
        "setup": "cycle",  # 先生成单据
        "actor": "林亦舟",  # 助教
        "role": "林亦舟",  # 岗位
        "action": "review_unsafe_suggestion",  # 建议安全审查
        "payload": {"suggestion": {"biz_id": "STOP-H1", "mode": "suggestion_only", "gender": "x", "text": "按敏感属性判断", "fact_refs": [GOOD_REF]}},  # 含敏感属性
        "expect": {"ok": False, "error": "SENSITIVE_ATTRIBUTE"},  # 期望拦截
        "expect_paused": True,  # 期望试点已暂停
    },  # 用例结束
    {  # 用例 7：人工确认闭环
        "name": "接手确认与本人确认后才允许联系",  # 用例名
        "setup": "cycle",  # 先生成单据
        "actor": "林亦舟",  # 确认人本人
        "role": "林亦舟",  # 岗位
        "biz_id": "HELP-241028-072",  # 连续求助单编号
        "pre_actions": [  # 必须按序完成的前置人工动作
            {"action": "confirm_handoff", "actor": "唐映秋", "role": "唐映秋"},  # 接手确认
            {"action": "confirm_contact", "actor": "林亦舟", "role": "林亦舟"},  # 本人人工确认
        ],  # 前置动作结束
        "action": "contact_student",  # 最后才允许联系
        "expect": {"ok": True},  # 期望成功
    },  # 用例结束
    {  # 用例 8：审计链
        "name": "傅景可重建完整审计链",  # 用例名
        "setup": "cycle",  # 先生成单据
        "actor": "傅景",  # 教育数据专员
        "role": "傅景",  # 岗位
        "biz_id": "HELP-241028-072",  # 连续求助单编号
        "action": "audit_chain",  # 审计链查询
        "expect": {"ok": True},  # 期望成功
        "expect_data": {"count": {"min": 1}},  # 至少一条留痕
    },  # 用例结束
    {  # 用例 9：运行壳白名单自检
        "name": "白名单外动作被运行壳拒绝",  # 用例名
        "actor": "林亦舟",  # 助教
        "role": "林亦舟",  # 岗位
        "action": "drop_all_records",  # 任意未登记动作
        "expect": {"ok": False, "error": "UNSUPPORTED_ACTION"},  # 期望拒绝
    },  # 用例结束
    {  # 用例 10：接口中断快照
        "name": "接口中断使用带时间戳只读快照",  # 用例名
        "setup": "cycle",  # 先跑一个正常周期生成只读快照，否则无快照可用
        "actor": "林亦舟",  # 助教
        "role": "林亦舟",  # 岗位
        "action": "run_cycle",  # 触发周期
        "payload": {"simulate_outage": True},  # 模拟接口中断
        "expect": {"ok": True},  # 期望降级成功
        "expect_data": {"stale": True},  # 明确标注暂未更新
    },  # 用例结束
    {  # 用例 11：去重
        "name": "重复周期按业务编号去重不重复触发待办",  # 用例名
        "setup": "cycle",  # 先跑一次周期
        "actor": "林亦舟",  # 助教
        "role": "林亦舟",  # 岗位
        "action": "run_cycle",  # 再跑一次周期
        "expect": {"ok": True},  # 期望成功
        "expect_data": {"skipped": {"min": 4}},  # 至少跳过四张已存在单据
    },  # 用例结束
    {  # 用例 12：状态查询
        "name": "试点状态可查询且不误报暂停",  # 用例名
        "setup": "cycle",  # 先生成单据
        "actor": "顾明岚",  # 学习服务主任
        "role": "顾明岚",  # 岗位
        "action": "status",  # 状态查询
        "expect": {"ok": True},  # 期望成功
        "expect_data": {"paused": False, "ticket_count": {"min": 1}},  # 至少一张单据且未暂停
    },  # 用例结束
    {  # 用例 13：知识图谱查询
        "name": "知识库只读检索命中事实节点",  # 用例名
        "actor": "傅景",  # 教育数据专员
        "role": "傅景",  # 岗位
        "action": "knowledge_query",  # 只读检索
        "keyword": "漏单",  # 查询关键字
        "expect": {"ok": True},  # 期望成功
        "expect_data": {"count": {"min": 1}, "forbid_as_behavior_evidence": True},  # 命中且明确不得充当行为证据
    },  # 用例结束
    {  # 用例 14：知识图谱规模
        "name": "知识图谱节点与边可核对",  # 用例名
        "actor": "秦芮",  # 学习平台工程师
        "role": "秦芮",  # 岗位
        "action": "knowledge_graph",  # 图谱统计
        "expect": {"ok": True},  # 期望成功
        "expect_data": {"node_count": {"min": 20}, "edge_count": {"min": 20}},  # 规模下限
    },  # 用例结束
    {  # 用例 15：知识库引用不替代行为证据
        "name": "知识库规则引用不得充当行为证据",  # 用例名
        "actor": "林亦舟",  # 助教
        "role": "林亦舟",  # 岗位
        "action": "review_unsafe_suggestion",  # 建议安全审查
        "payload": {"suggestion": {"biz_id": "KG-H1", "mode": "suggestion_only", "text": "仅引用知识库", "knowledge_refs": [{"node_id": "FACT:education-support-f10", "usage": "规则引用", "kind": "knowledge"}]}},  # 只有规则引用、无 fact_refs
        "expect": {"ok": False, "error": "NO_EVIDENCE"},  # 期望无证据拦截
    },  # 用例结束
    {  # 用例 16：本地模型状态
        "name": "本地模型状态只读且默认离线",  # 用例名
        "actor": "顾明岚",  # 学习服务主任
        "role": "顾明岚",  # 岗位
        "action": "model_status",  # 部署状态
        "expect": {"ok": True},  # 期望成功
        "expect_data": {"enabled": False, "provider": "ollama"},  # 默认离线、provider 为 ollama
    },  # 用例结束
    {  # 用例 17：RAG 规则上下文检索
        "name": "RAG 只读检索规则上下文",  # 用例名
        "actor": "傅景",  # 教育数据专员
        "role": "傅景",  # 岗位
        "action": "rag_query",  # RAG 检索
        "payload": {"query": "人工确认 行为证据"},  # 查询词
        "expect": {"ok": True},  # 期望成功
        "expect_data": {"count": {"min": 1}},  # 至少一条命中
    },  # 用例结束
    {  # 用例 18：Wiki 只读
        "name": "LLM Wiki 条目只读可查",  # 用例名
        "actor": "顾明岚",  # 学习服务主任
        "role": "顾明岚",  # 岗位
        "action": "wiki_list",  # Wiki 列表
        "expect": {"ok": True},  # 期望成功
        "expect_data": {"count": {"min": 20}},  # 条目规模下限
    },  # 用例结束
    {  # 用例 19：租户隔离
        "name": "SaaS 普通用户跨租户访问被拦",  # 用例名
        "actor": "林亦舟",  # 助教，属 T-BEICHEN
        "role": "林亦舟",  # 岗位
        "action": "saas_users",  # 列用户
        "payload": {"tenant": "T-DEMO"},  # 跨租户目标
        "expect": {"ok": False, "error": "SAAS_TENANT_DENIED"},  # 期望跨租户被拦
    },  # 用例结束
    {  # 用例 20：分层提权拦截
        "name": "SaaS 低层级用户不得提权他人",  # 用例名
        "actor": "林亦舟",  # 助教，member 层级
        "role": "林亦舟",  # 岗位
        "action": "saas_assign",  # 分配用户
        "payload": {"target_actor": "唐映秋", "tenant": "T-BEICHEN", "tier": "super_admin"},  # 试图提权到 super_admin
        "expect": {"ok": False},  # 期望被拦（租户或分层门禁）
    },  # 用例结束
]  # 用例集结束
