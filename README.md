# DrawIOAgent 接口自动化与 Agent 评测

[在线 Allure 报告](https://iamnotlsp.github.io/drawio-agent-api-automation/) · [GitHub Actions](https://github.com/iamnotlsp/drawio-agent-api-automation/actions/workflows/api-regression-self-hosted.yml) · [10 道评测题](tests/agent_eval/cases/) · [部署与回滚指南](deployment/README.md)

用 **pytest** 验证绘图、拼团和额度结算，用 **Python 图结构校验与 LLM-as-a-Judge** 评测绘图 Agent。每次应用推送到 `main` 后，**GitHub Actions** 自动检查生成的图是否符合业务要求、流式请求重试是否重复扣费、拼团成功后额度是否正确到账。

## 最新实测结果 · 2026-12-15

**68 / 68 条用例通过，0 失败，0 跳过。** 本轮包含 58 条接口与端到端用例、10 道 Agent 题。Allure 记录的测试耗时为 **4 分 16 秒**，不含构建和打包。被测应用提交为 `f3b073a`，可查阅[本轮报告快照](https://github.com/iamnotlsp/drawio-agent-api-automation/blob/36b4a72e76935a782bf569f6b9590e321d9f3a8f/docs/widgets/summary.json)。

| 测试范围 | 通过 / 执行 | 主要验证内容 |
| --- | ---: | --- |
| [DrawIOAgent](tests/drawio_agent/) | 30 / 30 | 接口契约、SSE 断线续传、取消、会话隔离、额度扣减与请求重放 |
| [拼团服务](tests/group_buy_market/) | 27 / 27 | 活动与商品匹配、锁单、重复结算、取消订单、用户数据隔离 |
| [跨系统 E2E](tests/e2e/test_credit_purchase_flow.py) | 1 / 1 | 三人支付成团后，异步回调能否给每人正确发放额度 |
| [Agent 评测](tests/agent_eval/test_diagram_eval.py) | 10 / 10 | 文本生图、图生图、局部编辑、配色修改 |

每道 Agent 题有三项结果。**Python 结构校验决定该题能否通过**，两项 LLM 评分用于分析执行过程和成图质量，不计入发布门禁。

| 评测维度 | 本轮结果 | 评判依据 |
| --- | --- | --- |
| `diagram_structure` | 10 通过 | Python 解析 draw.io XML，检查节点、分支标签、连线方向和应保持不变的画布元素 |
| `execution_quality` | 10 通过 | LLM 根据 Langfuse 和 SSE 记录核对模型选择与工具调用，其中 8 道由流水线评分，2 道经事后复核 |
| `diagram_quality` | 10 通过 | LLM 对照题目、评分规则和生成图的节点与边，判断业务逻辑是否正确 |

> [Actions 第 19 次回归](https://github.com/iamnotlsp/drawio-agent-api-automation/actions/runs/49543294480)中，测试和前后端打包成功。报告上传与推送遇到网络错误，整次工作流标红。随后使用同一批结果[补发报告成功](https://github.com/iamnotlsp/drawio-agent-api-automation/actions/runs/49546410457)。该轮未部署到生产环境。

## Agent 评测

### 实例 · 库存检查

[库存检查题](tests/agent_eval/cases/inventory_branch.json)要求 Agent 生成一张可编辑的流程图。下面按本轮返回的 [draw.io XML](https://github.com/iamnotlsp/drawio-agent-api-automation/blob/36b4a72e76935a782bf569f6b9590e321d9f3a8f/docs/data/attachments/3c308ff8346a25c3.xml) 重绘节点和连线。

```mermaid
flowchart LR
    A[提交订单] --> B{检查库存}
    B -->|有货| C[扣减库存]
    B -->|缺货| D[提示缺货]
```

1. **检查图结构。** Python 找到 4 个必需节点和 3 条指定连线。即使图里同时出现“有货”和“缺货”，只要两条分支接反，用例就会失败。
2. **检查执行过程。** 通过 SSE 返回的 `traceId` 关联 Langfuse。本次记录显示 `qwen3.7-plus` 成功调用了 `render_drawio_graph`。
3. **检查业务含义。** 裁判模型 `qwen-plus` 确认缺货路径终止于“提示缺货”。如果额外增加一条从“提示缺货”到“扣减库存”的连线，必需连线仍然齐全，但业务逻辑已出错。

[查看本题评分、理由和证据](https://github.com/iamnotlsp/drawio-agent-api-automation/blob/36b4a72e76935a782bf569f6b9590e321d9f3a8f/docs/data/attachments/2b155f88daf6e616.json) · [图结构解析](tests/agent_eval/graph.py) · [画布差异检查](tests/agent_eval/canvas.py) · [Langfuse 与 LLM 裁判](tests/agent_eval/evaluation.py)

### 固定评测集（Benchmark）

| 类型 | 数量 | 题目 |
| --- | ---: | --- |
| 文本生图 | 5 | 库存检查、新员工入职、稿件审核与返工、支付失败重试、并行构建与发布检查 |
| 上传图生图 | 2 | 根据[客服工单截图](tests/agent_eval/assets/ticket_routing.png)和[预约流程手绘图](tests/agent_eval/assets/appointment_sketch.png)重建可编辑流程图 |
| 局部修改 | 2 | 把“扣减库存”改成“预留库存”，在“确认库存 → 发货”之间插入“打印面单” |
| 风格修改 | 1 | 只修改节点填充色、边框色和连线颜色，保留位置、尺寸和连接关系 |

每道题在 [cases/](tests/agent_eval/cases/) 中用 JSON 描述输入、预期节点和边、评分规则。新增题目时使用唯一的 `caseId`，参考图或初始画布放入 [assets/](tests/agent_eval/assets/)。pytest 自动收集题目。

## 接口回归中的关键场景

- **[并发重复通知](tests/drawio_agent/test_credit.py)** 用 `ThreadPoolExecutor` 和 `Barrier` 同时发送 5 次相同的成团通知，核对订单状态、可用额度和累计发放额度，验证只入账一次。
- **[流式请求重放](tests/drawio_agent/test_chat_sse.py)** 断开 SSE 后按事件序号续传。对已完成的文本和图片请求复用 `requestId`，比较结束事件和账户余额，验证不会重复扣费。
- **[拼团购买额度](tests/e2e/test_credit_purchase_flow.py)** 三个用户加入同一队伍，创建待成团额度订单并依次支付。在限定时间内轮询订单和账户，逐人校验回调后的到账结果。

## CI/CD 与质量门禁

私有应用仓库 `DrawIOAgent` 的 `main` 收到推送后，应用工作流将完整提交 SHA 和 `release=true` 发送给[本仓库的回归工作流](.github/workflows/api-regression-self-hosted.yml)。Windows 自托管 Runner 检出该提交，用 Maven 构建两个 Java 服务，再通过 Docker Compose 启动 MySQL、Redis、RabbitMQ 和业务容器。

| 阶段 | 执行规则 |
| --- | --- |
| 回归 | 从 69 条用例中选出 68 条，先跑接口回归，再跑 Agent 评测。另 1 条交互式画布测试仅手动执行 |
| [发布门禁](conftest.py) | 在测试仓库 `main` 上指定应用 SHA 时启用 `--release-gate`。至少 58 条接口与 E2E 用例、10 道 Agent 题，所有选中用例必须通过，跳过也会阻断打包 |
| [打包](scripts/package_release.py) | 导出刚完成测试的 Linux amd64 镜像，并从同一应用提交构建 React 前端。发布包与 SHA-256 校验清单保留在 Runner 本机 |
| [报告](scripts/run_allure.ps1) | 测试失败也会尝试生成报告。Actions 附件保留 14 天，最新 Allure 页面发布到 GitHub Pages。附件上传失败会重试一次，报告推送最多尝试三次 |
| [生产发布](scripts/upload_release.py) | 需回归作业成功、`release=true`、`DRAWIO_CD_ENABLED=true`。发布前复核应用 `main` 当前 SHA、Runner 和文件摘要，跳过已过时的提交 |
| [健康检查与回滚](deployment/activate.py) | 仅更新绘图后端与前端。切换后若业务接口或首页校验失败，尝试恢复上一版镜像和网页入口。拼团服务与数据库不在回滚范围内 |

[离线部署测试](checks/release_checks.py)覆盖后端启动异常、前端校验失败、传输损坏和回滚中断后的恢复。报告发布和生产部署是两个独立任务，生产部署依赖整个回归作业成功，包括报告附件上传和报告提交。

手动验证指定版本时，在 [Actions](https://github.com/iamnotlsp/drawio-agent-api-automation/actions/workflows/api-regression-self-hosted.yml) 点 **Run workflow**，选择 `main`，填入应用的 40 位 `drawio_sha`，保持 `release` 未勾选即可只测试和打包。留空 SHA 则测试 Runner 本地源码，不打包、不部署。

## 本地运行

### 只查看用例

在仓库根目录用 PowerShell 执行。建议使用 Python 3.13。以下命令只收集用例，无需启动业务服务或配置模型密钥。

```powershell
python -m pip install -r requirements.txt
python -X utf8 -m pytest --collect-only -q
python -X utf8 -m pytest --collect-only -q -m "not ai_quality or agent_eval"
```

### 已有测试服务

默认使用 `127.0.0.1:8091` 和 `127.0.0.1:8092`。用例会创建订单和修改测试账户额度，请使用隔离环境。**部分 SSE 成功路径和 Agent 评测会调用付费模型**，即使排除 `ai_quality` 也仍有模型调用。

```powershell
# 只读冒烟检查，验证智能体配置和 JSON Schema
python -X utf8 -m pytest tests/drawio_agent/test_agent_config.py -q

# 只跑接口与跨系统回归
python -X utf8 -m pytest -m "not ai_quality" -v

# 单独评测库存检查题，需配置模型和 Langfuse 凭据
python -X utf8 -m pytest tests/agent_eval -k inventory-branch-v1 -q -s
```
