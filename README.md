# 学习支持与辅导协作智能体系统

> 北辰在线学院「学习掉队以后才收到提醒」场景 · 综合项目 · 邹海建（f25011444）

本仓库把「学习支持与辅导协作」从业务调研做到可运行原型：**求助归集 → 连续求助识别 → 人工确认 → 交接单 → 支持建议 → 审计留痕**。AI 只做识别与建议，不自动联系学生、不自动定性或评分。

---

## 一、项目简介

- **业务问题**：学生求助散落在群聊与作业评论中，助教常漏掉连续求助；播放时长高被误判为「已掌握」。
- **业务目标**：首次响应 26h → 8h、重复求助率 35% → 15%；两班试点漏单 < 2%，且必须人工确认后再联系学生。
- **系统边界**：只做求助归集、连续求助识别、交接单五要素校验、附行为证据的支持建议；不自动联系学生、不自动评分/定性/处分。
- **技术栈**：FastAPI + Python 3.11+ + 自研 Harness 回放壳；本地知识图谱 / RAG / LLM Wiki；Ollama 本地模型；六角色 RBAC + 多租户；**零外部中间件**。
- **五类过程材料**：`学习支持与辅导协作-业务挖掘报告.md`、`docs/访谈纪要.md`、`学习支持与辅导协作-现场调研报告.md`、`docs/需求定义报告.md`、`docs/技术方案.md`（另有 `.docx`）。

## 二、运行步骤

```bash
cd learning-support-project
python -m pip install -r requirements.txt        # 仅 fastapi / uvicorn 两项

# 1) 分阶段验证（不需要模型、不需要网络）
python scripts/verify_stage1.py                  # 配置/统一结构/权限/安全
python scripts/verify_stage2.py                  # 采集/识别/交接/人工确认/审计
python scripts/verify_harness.py                 # Harness 13 项
python scripts/verify.py                         # 端到端 63 项

# 2) 启动服务
python server.py                                 # 默认 http://127.0.0.1:8765
# 浏览器打开 http://127.0.0.1:8765/ 即控制台网页（Accept: text/html）
# 接口概览：GET /health、GET /api/v1/status
```

> 运行时状态写入 `data/state/`，已加入 `.gitignore`；仓库内只保留可读的构建产物与合成样本。

## 三、依赖

| 类型 | 内容 |
| --- | --- |
| Python | 3.11+（启动时强制校验，低于 3.11 拒启） |
| 第三方 | `fastapi>=0.110,<1.0`、`uvicorn>=0.27,<1.0`（见 `requirements.txt`） |
| 其他 | 配置解析、JSONL 存储、审计、权限、知识图谱、RAG、Harness 全部为标准库实现 |
| 本地模型（可选） | Ollama + `qwen3.5:4b`，默认 `model.enabled: false`；开启方法见 `docs/技术方案.md` §6 |

## 四、部署地址

**线上控制台**：https://learning-support-agent.app.workbuddy.host/?sharecode=QMWX2K5PS2

> 必须带 `?sharecode=QMWX2K5PS2`，去掉会返回「链接不完整」。浏览器访问根路径返回控制台网页；带身份头访问 `/api/v1/status` 返回统一 JSON。

## 五、测试方法

| 命令 | 覆盖 | 结果 |
| --- | --- | --- |
| `python -m compileall -q app harness scripts server.py` | 语法编译 | 通过 |
| `python scripts/verify_stage1.py` | 配置/统一结构/权限/安全审查 | STAGE1 OK |
| `python scripts/verify_stage2.py` | 采集/识别/交接/人工确认/审计链 | STAGE2 OK |
| `python scripts/verify_harness.py` | Harness 用例、隔离、白名单、回放 | HARNESS OK: 13 |
| `python scripts/verify_local_model.py` | 本地模型/离线降级链路 | LOCAL MODEL OK: 6 |
| `python scripts/verify.py` | 端到端（含 FastAPI 实起服务） | ALL CHECKS PASSED: 63 |
| `python -m harness --list` | 内置回归用例清单 | 20 条 |
| `python -m harness --json` | 逐用例回放报告 | `data/state/harness_report.json` |

完整输出与逐项说明见 [`docs/测试工具使用报告.md`](docs/测试工具使用报告.md)。

## 六、已知局限

1. 全部业务样本为**合成只读样本**，非真实学生数据；26h/35%/900 条/6 分钟均为量级参考，不是验收基线。
2. 本地模型默认关闭；无 Ollama 时使用离线规则建议并明确标注，不冒充模型输出。
3. 未实现真实 LMS/直播/工单接口对接；跨系统状态统一视图仍属待核实事项。
4. 停止条件条目、修复队列责任人、90 天留存期限等按访谈标注为**待核实**，不写成已确认结论。
5. 线上链接依赖 WorkBuddy 分享码服务，非长期稳定托管；本地运行是可复现的验收路径。

## 目录速览

```
app/            14 个业务模块（配置/契约/门禁/业务/知识/模型/接口）
harness/        自研运行壳：用例、断言、隔离、回放、CLI
scripts/        构建与分阶段验证脚本
data/sources/   3 份合成只读样本
data/knowledge/ 本地 JSON 知识图谱、Wiki、图谱源表
data/prompts/   运行时提示词模板
docs/           技术方案、需求定义、访谈纪要、测试报告、架构设计
web/            单文件控制台网页
evidence/       PR / Issue 协作记录截图
```

## 协作与开源

- PR / Issue 记录见 [`evidence/`](evidence/)。
- 三份核查报告的扣分点与本次改动逐条对照见 [`docs/修改对照说明.md`](docs/修改对照说明.md)。
- 许可：MIT，见 [`LICENSE`](LICENSE)。
