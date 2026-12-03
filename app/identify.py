"""识别模块：按业务编号归集求助、识别连续求助，只输出提示信号，不判断学生是否理解。"""  # 模块说明：f10/f11/f31 的落地
# 播放时长高只作为「需人工核对」信号，绝不生成「已掌握」结论
from datetime import datetime, timedelta  # 时间窗计算：连续求助合并
from app.config_loader import get  # 配置读取：合并窗口与分组键
from app.response import ok  # 统一返回结构


def _parse_time(value):  # 解析事件时间字符串
    """
    入参：value（时间字符串，支持 ISO-8601）。
    出参：datetime 或 None。
    失败时的行为：格式不可解析返回 None，调用方按「不合并」保守处理，避免误判连续求助。
    """
    try:  # 捕获格式错误
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))  # 兼容 Z 结尾的 UTC 写法
    except (ValueError, TypeError):  # 空值或非日期字符串
        return None  # 返回不可解析标记


def _split_clusters(records, window):  # 按时间窗把同一学生的求助切成连续簇
    """
    入参：records（同组记录列表）、window（timedelta 合并窗口）。
    出参：list[list[dict]]，每个子列表是一簇连续求助。
    失败时的行为：时间不可解析时每条单独成簇，绝不把不确定记录合并成一单。
    """
    clusters = []  # 累积分簇结果
    current = []  # 当前簇
    last_ts = None  # 当前簇最后一条的时间
    for record in records:  # 按事件时间升序遍历
        ts = _parse_time(record.get("event_time"))  # 解析本条时间
        if ts is None or not current or last_ts is None or ts - last_ts > window:  # 时间缺失或超出窗口则另起一簇
            current = [record]  # 新簇以本条开始
            clusters.append(current)  # 加入结果
        else:  # 仍在窗口内
            current.append(record)  # 并入当前簇
        last_ts = ts  # 更新簇内最后时间
    return clusters  # 返回全部分簇


def identify_repeated_help(records, config):  # 生成求助候选单并标记连续求助
    """
    入参：records（通过质量校验的记录列表）、config（配置 dict）。
    出参：统一结构；data 含 tickets 列表与 ticket_count。
    失败时的行为：records 非列表按空列表处理，返回空 tickets；不抛异常。
    """
    window = timedelta(hours=float(get(config, "identify.repeat_window_hours", 24)))  # 合并窗口来自配置
    merge_keys = get(config, "identify.merge_keys", []) or []  # 分组键来自配置
    groups = {}  # 按分组键聚合同一学生同一问题的求助
    for record in records if isinstance(records, list) else []:  # 只处理列表输入
        if not isinstance(record, dict):  # 跳过非对象记录
            continue  # 不生成候选单
        key = tuple(str(record.get(field, "")) for field in merge_keys)  # 构造分组键
        groups.setdefault(key, []).append(record)  # 加入对应分组
    tickets = []  # 累积候选单
    for group in groups.values():  # 逐组处理
        ordered = sorted(group, key=lambda item: str(item.get("event_time", "")))  # 按时间升序，保证分簇可复现
        for cluster in _split_clusters(ordered, window):  # 拆成连续求助簇
            first = cluster[0]  # 以簇内首条为主记录
            refs = [{"source_ref": item.get("source_ref"), "event_time": item.get("event_time"), "channel": item.get("channel")} for item in cluster]  # 每条建议附实际行为证据
            flags = []  # 需人工核对的信号
            # 关键卡点：播放时长高但实际挂播放器不能认定已理解，只标记转人工核对，不输出掌握结论（f11/f31）
            if any(str(item.get("event_type", "")).startswith("playback_high") for item in cluster):  # 命中高播放时长信号
                flags.append("playback_high_needs_human_check")  # 标记异常，暂停任何理解判定
            if len(cluster) > 1:  # 同一窗口内多次求助
                flags.append("repeated_help")  # 标记连续求助漏接风险（f10）
            ticket = {"biz_id": str(first.get("biz_id")), "related_biz_ids": sorted({str(item.get("biz_id")) for item in cluster}), "student_id": first.get("student_id"), "topic": first.get("topic"), "repeated": len(cluster) > 1, "request_count": len(cluster), "fact_refs": refs, "signal_flags": flags, "current_version": first.get("current_version")}  # 候选单只含事实与信号，不含任何能力判断
            tickets.append(ticket)  # 加入结果集
    return ok({"tickets": tickets, "ticket_count": len(tickets)})  # 返回统一结构
