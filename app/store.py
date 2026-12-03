"""存储模块：业务状态只用追加事件表示，快照由事件派生，保证错误结果不覆盖原始记录。"""  # 模块说明：append-only 是 f15/f45 红线的落地手段
# 只用标准库，不引入数据库、缓存或消息队列等未被要求的中间件
import csv  # 读取 CSV 样本源：群聊与作业评论
import json  # 读写 JSON / JSONL：事件、审计、快照
import os  # 原子替换文件：避免半写状态
from datetime import datetime, timezone  # 生成带时区的时间戳，用于快照与事件
from pathlib import Path  # 路径对象：统一处理 Windows 与 POSIX 路径

from app.config_loader import abs_path  # 配置路径解析：所有落盘位置来自 config.yaml


class StoreError(Exception):  # 存储错误统一异常，由上层转换成统一返回结构
    """存储错误异常；无入参，抛出时由调用方转为 fail 结构。"""  # 异常说明：不吞错
    pass  # 不携带额外状态，保留默认异常行为


def now_iso():  # 生成 UTC ISO-8601 时间戳
    """
    入参：无。
    出参：形如 "2026-11-12T08:00:00+00:00" 的字符串。
    失败时的行为：不抛异常；系统时钟异常由运行时直接暴露。
    """
    return datetime.now(timezone.utc).isoformat(timespec="seconds")  # 精确到秒，避免同名事件时间戳抖动


class Store:  # 本地文件存储：事件日志、修复队列、快照、只读样本源
    """存储对象；构造时按 config.yaml 解析全部路径并确保状态目录存在。"""  # 类说明：不持有任何外部连接

    def __init__(self, config):  # 初始化全部落盘路径
        """
        入参：config（配置 dict）。
        出参：无（构造 Store 实例）。
        失败时的行为：路径配置非法抛 ConfigError；建目录失败抛 StoreError。
        """
        self.config = config  # 保存配置引用，供后续读取业务阈值
        self.events_path = abs_path(config, "paths.events_log")  # 业务事件日志（append-only，原始记录）
        self.audit_path = abs_path(config, "paths.audit_log")  # 审计日志（append-only）
        self.repair_path = abs_path(config, "paths.repair_queue")  # 人工修复队列（append-only）
        self.snapshot_path = abs_path(config, "paths.snapshot")  # 只读快照文件（可重放的派生结果）
        self.state_dir = abs_path(config, "paths.state_dir")  # 状态目录
        self.sources_dir = abs_path(config, "paths.sources_dir")  # 样本源目录（只读）
        try:  # 捕获建目录失败
            self.state_dir.mkdir(parents=True, exist_ok=True)  # 幂等创建状态目录
        except OSError as exc:  # 权限不足或路径被文件占用
            raise StoreError(f"状态目录不可用: {exc}") from exc  # 抛错，不降级到内存态

    def _append_jsonl(self, path, record):  # 以追加方式写入一行 JSON
        """
        入参：path（目标文件）、record（可序列化 dict）。
        出参：写入后的 record（含自动补齐的 ts）。
        失败时的行为：目录不可用或序列化失败抛 StoreError，绝不覆盖已有行。
        """
        payload = dict(record)  # 复制一份，避免修改调用方对象
        payload.setdefault("ts", now_iso())  # 每条记录强制带时间戳，供审计重放
        try:  # 捕获序列化与写入错误
            line = json.dumps(payload, ensure_ascii=False)  # 中文原样落盘，便于人工核对
            with open(path, "a", encoding="utf-8") as handle:  # 追加模式：不截断原文件
                handle.write(line + "\n")  # 一行一条，保证 append-only
                handle.flush()  # 立即刷盘，避免进程中断丢失留痕
        except (OSError, TypeError, ValueError) as exc:  # 文件不可写或对象不可序列化
            raise StoreError(f"追加记录失败: {exc}") from exc  # 抛错，由上层转统一结构
        return payload  # 返回实际落盘内容

    def _read_jsonl(self, path):  # 顺序读取 JSONL 全部记录
        """
        入参：path（JSONL 文件路径）。
        出参：list[dict]，保持文件原有顺序。
        失败时的行为：文件不存在返回空列表；出现坏行抛 StoreError，不静默丢弃证据。
        """
        if not path.exists():  # 首次运行尚无日志文件
            return []  # 返回空列表，等价于「暂无事件」
        records = []  # 累积结果
        line_no = 0  # 预置行号，保证 open 失败时报错信息也可构造
        try:  # 捕获读取与解析错误
            with open(path, "r", encoding="utf-8") as handle:  # 顺序读取
                for line_no, line in enumerate(handle, start=1):  # 保留行号用于报错定位
                    if not line.strip():  # 跳过空行
                        continue  # 空行不是证据
                    records.append(json.loads(line))  # 解析一行 JSON
        except (OSError, json.JSONDecodeError) as exc:  # 文件损坏或被占用
            raise StoreError(f"读取 {path.name} 第 {line_no} 行失败: {exc}") from exc  # 抛错，防止证据链断裂
        return records  # 按写入顺序返回

    def append_event(self, event):  # 追加业务事件（唯一的状态写入口）
        """
        入参：event（业务事件 dict，须含 type）。
        出参：实际落盘的事件 dict。
        失败时的行为：缺 type 抛 StoreError；写失败抛 StoreError，不修改任何既有事件。
        """
        if not isinstance(event, dict) or not event.get("type"):  # 事件必须有类型，否则无法重放
            raise StoreError("业务事件缺少 type 字段")  # 抛错，避免写入不可重建的脏事件
        return self._append_jsonl(self.events_path, event)  # 只追加，不覆盖原记录（f15 红线）

    def read_events(self):  # 读取全部业务事件
        """
        入参：无。
        出参：list[dict]，按写入顺序。
        失败时的行为：坏行抛 StoreError。
        """
        return self._read_jsonl(self.events_path)  # 复用 JSONL 读取逻辑

    def append_repair(self, record):  # 脏数据进人工修复队列
        """
        入参：record（脏数据记录 dict）。
        出参：实际落盘的队列记录 dict。
        失败时的行为：写失败抛 StoreError；记录本身不进入自动推荐样本。
        """
        queued = dict(record)  # 复制原记录，保留原始字段供人工核对
        queued["queue_status"] = "waiting_human"  # 明确标记等待人工确认，禁止自动回流
        return self._append_jsonl(self.repair_path, queued)  # 追加到独立队列文件

    def append_audit(self, record):  # 追加审计记录（独立文件，永不被业务事件覆盖）
        """
        入参：record（审计 dict）。
        出参：实际落盘的审计 dict。
        失败时的行为：写失败抛 StoreError；不做覆盖、不做去重，保证证据链完整。
        """
        return self._append_jsonl(self.audit_path, record)  # 复用追加逻辑，路径来自 config.yaml

    def read_audit(self):  # 读取全部审计记录
        """
        入参：无。
        出参：list[dict]，按写入顺序。
        失败时的行为：坏行抛 StoreError，不返回残缺证据链。
        """
        return self._read_jsonl(self.audit_path)  # 复用 JSONL 读取逻辑

    def read_repairs(self):  # 读取人工修复队列
        """
        入参：无。
        出参：list[dict]。
        失败时的行为：文件不存在返回空列表；坏行抛 StoreError。
        """
        return self._read_jsonl(self.repair_path)  # 复用 JSONL 读取逻辑

    def write_snapshot(self, obj):  # 原子写入只读快照（派生数据，可覆盖）
        """
        入参：obj（可序列化的快照对象）。
        出参：写入后的对象。
        失败时的行为：序列化或写失败抛 StoreError；先写临时文件再替换，不产生半写文件。
        """
        tmp = self.snapshot_path.with_name(self.snapshot_path.name + ".tmp")  # 临时文件与目标同目录，保证替换原子
        try:  # 捕获序列化与替换错误
            with open(tmp, "w", encoding="utf-8") as handle:  # 写临时文件，不直接动正式快照
                json.dump(obj, handle, ensure_ascii=False, indent=2)  # 缩进便于人工核对
            os.replace(tmp, self.snapshot_path)  # 原子替换，读者只会看到完整快照
        except (OSError, TypeError, ValueError) as exc:  # 写失败或不可序列化
            raise StoreError(f"写快照失败: {exc}") from exc  # 抛错，由上层标记「暂未更新」
        return obj  # 返回写入内容

    def read_snapshot(self, default=None):  # 读取只读快照
        """
        入参：default（文件不存在时的返回值）。
        出参：快照对象或 default。
        失败时的行为：文件损坏抛 StoreError，不把损坏数据当实时状态用。
        """
        if not self.snapshot_path.exists():  # 尚未生成快照
            return default  # 返回调用方给定的缺省值
        try:  # 捕获解析错误
            with open(self.snapshot_path, "r", encoding="utf-8") as handle:  # 读取快照
                return json.load(handle)  # 解析 JSON
        except (OSError, json.JSONDecodeError) as exc:  # 文件损坏
            raise StoreError(f"快照不可读: {exc}") from exc  # 抛错，触发只读降级逻辑

    def read_csv(self, name):  # 读取样本源 CSV
        """
        入参：name（sources_dir 下的文件名）。
        出参：list[dict]，每行一条记录。
        失败时的行为：文件不存在返回空列表；编码或格式错误抛 StoreError。
        """
        path = self.sources_dir / name  # 拼接样本源路径，只读不写
        if not path.exists():  # 源不可用等价于接口中断
            return []  # 返回空列表，由采集层切换只读快照
        try:  # 捕获读取错误
            with open(path, "r", encoding="utf-8-sig", newline="") as handle:  # utf-8-sig 兼容带 BOM 的 CSV，避免首列名带不可见字符
                return list(csv.DictReader(handle))  # 按表头转成 dict 列表
        except (OSError, csv.Error) as exc:  # 文件被占用或 CSV 格式异常
            raise StoreError(f"读取样本源 {name} 失败: {exc}") from exc  # 抛错，不吞脏数据

    def read_json(self, name, default=None):  # 读取样本源 JSON
        """
        入参：name（sources_dir 下的文件名）、default（文件不存在时的返回值）。
        出参：解析后的对象或 default。
        失败时的行为：文件不存在返回 default；解析失败抛 StoreError。
        """
        path = self.sources_dir / name  # 拼接样本源路径，只读不写
        if not path.exists():  # 源不可用等价于接口中断
            return default  # 返回缺省值，由采集层处理
        try:  # 捕获解析错误
            with open(path, "r", encoding="utf-8") as handle:  # 明确 UTF-8
                return json.load(handle)  # 解析 JSON
        except (OSError, json.JSONDecodeError) as exc:  # 文件损坏
            raise StoreError(f"读取样本源 {name} 失败: {exc}") from exc  # 抛错，不用猜测内容
