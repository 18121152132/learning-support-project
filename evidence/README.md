# PR / Issue 协作证据

> 对应 11/26 核查报告「PR/Issue 截图」核查项。本目录保存仓库真实协作记录的页面截图，链接均可公开访问核对。

## 1. Pull Request #1

- **链接**：https://github.com/18121152132/learning-support-project/pull/1
- **标题**：docs: 补充 README（目录说明 + 已收录/未收录对照）
- **提出者**：yaolingyu0531（开源协作同学）
- **状态**：Open，1 个 commit，1 条评论
- **内容**：只新增一个 `README.md`，补齐目录结构与「当前收录状态」对照表，明确指出 `app/`、`harness/`、`server.py`、`config.yaml`、`requirements.txt` 尚未收录。
- **截图**：[`pr-1-screenshot.png`](pr-1-screenshot.png)

### 本轮对该 PR 的响应

该 PR 指出的「未收录」问题已在本轮修复：完整源码（`app/`、`harness/`、`scripts/`、`data/`、`server.py`、`config.yaml`、`requirements.txt`、`web/`）已合入主分支，并在仓库根目录补齐 README。PR 提出的核心意见得到落实。

## 2. Issue / Pull Request 入口

- **Issues**：https://github.com/18121152132/learning-support-project/issues
- **Pull requests**：https://github.com/18121152132/learning-support-project/pulls

仓库已开启 Issues 与 Pull requests 入口，公开可访问，可作为后续协作与问题跟踪通道。

## 3. 迭代过程证据

提交历史可通过以下链接核对，本轮补充提交采用分阶段、有意义的信息，而非单日批量上传：

```bash
git log --oneline --decorate -20
```

- 11/12 阶段：需求模板 → 全量实现 → FastAPI/Harness 改造 → 知识图谱/Ollama → 技术方案文档
- 11/19 阶段：控制台网页 → GitHub 上传（替换旧产物）
- 12/03 阶段：按三份核查报告的扣分点补齐 README / LICENSE / 五类过程文档 / 完整源码 / 测试报告 / 协作证据
