# 学习支持与辅导协作智能体系统

> 北辰在线学院「学习掉队以后才收到提醒」场景 · 综合项目 · 邹海建（f25011444）

本仓库把「学习支持与辅导协作」从业务调研做到可运行原型：**求助归集 → 连续求助识别 → 人工确认 → 交接单 → 支持建议 → 审计留痕**。AI 只做识别与建议，不自动联系学生、不自动定性或评分。

本次版本在原有原型之上，补齐了面向使用者的网站形态：**落地页 → 注册/登录 → 个人控制台**，并新增「我的求助」「学习知识库」「智能问答」三项可用能力。页面不向使用者暴露代码、接口路径与系统内部信息。

---

## 一、项目简介

- **业务问题**：学生求助散落在群聊与作业评论中，助教常漏掉连续求助；播放时长高被误判为「已掌握」。
- **业务目标**：首次响应 26h → 8h、重复求助率 35% → 15%；两班试点漏单 < 2%，且必须人工确认后再联系学生。
- **系统边界**：只做求助归集、连续求助识别、交接单五要素校验、附行为证据的支持建议；不自动联系学生、不自动评分/定性/处分。
- **技术栈**：FastAPI + Python 3.11+ + 自研 Harness 回放壳；本地知识图谱 / RAG / LLM Wiki；六角色 RBAC + 多租户；HMAC 签名会话；**零外部中间件、零前端框架**。
- **五类过程材料**：`学习支持与辅导协作-业务挖掘报告.md`、`docs/访谈纪要.md`、`学习支持与辅导协作-现场调研报告.md`、`docs/需求定义报告.md`、`docs/技术方案.md`（另有 `.docx`）。

## 二、运行步骤

```bash
cd learning-support-project
python -m pip install -r requirements.txt        # 仅 fastapi / uvicorn 两项

# 0) 初始化账号文件（首次运行；密码只存加盐哈希，明文不落盘）
python scripts/init_accounts.py

# 1) 分阶段验证（不需要模型、不需要网络）
python scripts/verify_stage1.py                  # 配置/统一结构/权限/安全
python scripts/verify_stage2.py                  # 采集/识别/交接/人工确认/审计
python scripts/verify_harness.py                 # Harness 回放
python scripts/verify.py                         # 端到端 63 项
python scripts/verify_auth.py                    # 注册登录/求助隔离 37 项
python scripts/verify_library.py                 # 学习知识库 20 项

# 2) 启动服务
python server.py                                 # 默认 http://127.0.0.1:8765
# 浏览器打开 http://127.0.0.1:8765/  → 落地页；/login → 注册登录；/console → 控制台（需登录）
```

> 运行时状态写入 `data/state/`（会话、账号、求助记录），已加入 `.gitignore`；仓库内只保留可读的构建产物与合成样本。

## 三、本次版本新增能力

| 能力 | 说明 |
| --- | --- |
| 注册 / 登录 | 手机号为账号、密码需大于 6 位；PBKDF2-HMAC-SHA256 加盐哈希；HMAC 签名会话 + HttpOnly Cookie；账号密码不匹配与重复注册均有明确提示；手机号对外脱敏。 |
| 我的求助 | 有可提交的求助入口；内容 2–1000 字，带分类；提交后持久化到 JSON 文件，刷新与重新登录后仍在。普通用户只能看到自己的求助，管理员可查看全部求助完整内容；数据按 `account_key`（手机号+账号盐派生）隔离，不落明文手机号。 |
| 学习知识库 | 30 篇文章、7 个分类（学习方法 / 时间管理 / 学科学习 / 学术技能 / 考试备考 / 资源导航 / 学习心理）；支持关键词加权检索、分类筛选、详情阅读、相关阅读；文章内可跳转百度、必应、中国知网等外部网页（`target="_blank" rel="noopener noreferrer"`），外部网页由第三方网站提供。 |
| 智能问答 | 只答通用知识与流程；命中「给学生打分/定性」类问法直接拒答；未配置大模型密钥时降级为已审定 FAQ + 本地知识库检索，不编造知识。密钥只从环境变量读取，不写入配置或代码。 |
| 控制台 | 统一动作代理，页面只展示业务动作，不暴露内部接口路径；去掉所有「处理结果」框，改用轻提示与详情弹窗。 |

## 四、依赖

| 类型 | 内容 |
| --- | --- |
| Python | 3.11+（启动时强制校验，低于 3.11 拒启） |
| 第三方 | `fastapi>=0.110,<1.0`、`uvicorn>=0.27,<1.0`（见 `requirements.txt`） |
| 其他 | 配置解析、JSONL 存储、审计、权限、知识图谱、RAG、Harness、会话与密码哈希全部为标准库实现 |
| 本地模型（可选） | Ollama + `qwen3.5:4b`，默认 `model.enabled: false`；开启方法见 `docs/技术方案.md` §6 |
| 云端问答（可选） | OpenAI 兼容 `chat/completions`，默认 `llm_qa.enabled: false`；密钥环境变量名见 `config.yaml` |

## 五、部署地址

**线上控制台**：https://learning-support-agent.app.workbuddy.host/?sharecode=QMWX2K5PS2

> 必须带 `?sharecode=QMWX2K5PS2`，去掉会返回「链接不完整」。

## 六、测试方法

| 命令 | 覆盖 | 结果 |
| --- | --- | --- |
| `python -m compileall -q app harness scripts server.py` | 语法编译 | 通过 |
| `python scripts/verify_stage1.py` | 配置/统一结构/权限/安全审查 | STAGE1 OK |
| `python scripts/verify_stage2.py` | 采集/识别/交接/人工确认/审计链 | STAGE2 OK |
| `python scripts/verify_harness.py` | Harness 用例、隔离、白名单、回放 | HARNESS OK |
| `python scripts/verify_local_model.py` | 本地模型/离线降级链路 | LOCAL MODEL OK |
| `python scripts/verify.py` | 端到端（含 FastAPI 实起服务） | ALL CHECKS PASSED: 63 |
| `python scripts/verify_auth.py` | 注册登录、求助持久化、账户隔离、管理员全量、越权拒绝 | AUTH OK: 37 |
| `python scripts/verify_library.py` | 知识库加载、检索排序、分类过滤、详情、外链白名单、门禁 | LIBRARY OK: 20 |
| `python -m harness --list` | 内置回归用例清单 | 20 条 |
| `python -m harness --json` | 逐用例回放报告 | `data/state/harness_report.json` |

完整输出与逐项说明见 [`docs/测试工具使用报告.md`](docs/测试工具使用报告.md)。

## 七、业务红线（仍然生效）

只提示不自动执行；联系学生须人工确认且本人执行；知识库/RAG 仅作规则解释上下文，不构成行为证据；越权拦截留痕；不自动联系学生、不自动评分/定性；停止条件暂停试点；审计链可重建。

## 八、已知局限

1. 全部业务样本为**合成只读样本**，非真实学生数据；26h/35%/900 条/6 分钟均为量级参考，不是验收基线。
2. 本地模型与云端问答默认关闭；无 Ollama / 无密钥时使用离线规则建议与已审定 FAQ，并明确标注，不冒充模型输出，不编造知识。
3. 未实现真实 LMS/直播/工单接口对接；跨系统状态统一视图仍属待核实事项。
4. 停止条件条目、修复队列责任人、90 天留存期限等按访谈标注为**待核实**，不写成已确认结论。
5. 知识库外链跳转到第三方网站，其内容与可用性由第三方负责，本系统不做抓取与背书。
6. 线上链接依赖 WorkBuddy 分享码服务，非长期稳定托管；本地运行是可复现的验收路径。

## 目录速览

```
app/            业务模块（配置/契约/门禁/业务/知识/模型/接口）+ 认证、求助、知识库、问答
harness/        自研运行壳：用例、断言、隔离、回放、CLI
scripts/        构建、账号初始化与分阶段验证脚本
data/sources/   3 份合成只读样本
data/knowledge/ 本地 JSON 知识图谱、Wiki、FAQ、学习知识库（library.json）
data/prompts/   运行时提示词模板（含问答系统提示词）
docs/           技术方案、需求定义、访谈纪要、测试报告、架构设计
web/            三个页面：landing.html 落地页 / login.html 注册登录 / index.html 控制台
技术方案/       本次提交的核心源码快照（app/api.py、web/index.html）
evidence/       PR / Issue 协作记录截图
```

## 协作与开源

- PR / Issue 记录见 [`evidence/`](evidence/)。
- 三份核查报告的扣分点与本次改动逐条对照见 [`docs/修改对照说明.md`](docs/修改对照说明.md)。
- 许可：MIT，见 [`LICENSE`](LICENSE)。
