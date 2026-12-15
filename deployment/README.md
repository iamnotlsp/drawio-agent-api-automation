# DrawIOAgent 自动部署与回滚

`DrawIOAgent` 的 `main` 推送触发测试仓库。本机 Runner 通过回归后构建 React，导出刚跑过测试的容器镜像。生产任务通过 SSH 传输这两份文件。服务器只更新 `drawio-agent` 和 `/www/wwwroot/drawio-web`。拼团仍参与测试，线上拼团镜像、数据库、RabbitMQ 和 `.env` 保持不变。

## 首次启用

### 1. 准备安装包

这台 Windows 电脑已准备好 `E:\DrawIOAgent-Releases\cd-setup\drawio-cd-install.tar.gz`。只上传这个文件到服务器 `/root/`。它包含两个脚本和一把公钥。私钥留在本机 `%USERPROFILE%\.ssh\drawio_cd_ed25519`，请勿上传到服务器、仓库、聊天或测试报告。

后续修改接收脚本后，可在测试仓库用 Python 3.11+ 重新打包。脚本会复用本机已有的专用密钥对。

```powershell
python -X utf8 scripts/prepare_cd.py
Get-FileHash E:\DrawIOAgent-Releases\cd-setup\drawio-cd-install.tar.gz
```

### 2. 在云服务器安装一次

服务器需要 Linux amd64、`/usr/bin/python3` 3.6.8 或更高版本、OpenSSH、sudo 和 Docker Compose v2。安装器在创建账号前会加载接收脚本，检查解释器和标准库。3.6.8 用于兼容旧系统，生产环境建议选用仍受安全维护的 Python 版本。Windows Runner 仍使用 Python 3.11+。

使用目前部署的 `/www/wwwroot/drawio-agent/docker-compose.yml` 和 `docker-compose.override.yml`。保留补充文件里的生产配置，确认其中绘图镜像标签与正在运行的容器一致。两份 Compose 文件及项目目录只允许受信任管理员修改，禁止通过网站访问部署目录。

用 root 在原服务器执行，先核对 SHA256 与本地一致。

```bash
cd /root
sha256sum drawio-cd-install.tar.gz
```

校验通过后安装。不会启动或停止 Java 服务。

```bash
(
set -eu
dir=$(mktemp -d /root/drawio-cd-setup-XXXXXXXX)
tar -xzf /root/drawio-cd-install.tar.gz -C "$dir"
cd "$dir"
bash install.sh "$dir/drawio_cd_ed25519.pub"
)
```

安装会创建专用账号 `drawio-deploy`、受限 SSH 公钥、仅允许无参数执行接收程序的 sudo 规则及 `/usr/local/sbin/drawio-deploy`。部署密钥只能运行接收程序，不能开交互终端。能发布代码的密钥仍属高权限凭据，务必保护。更新安装包时会替换这个专用账号的部署公钥。

若前端通过 Nginx 直接提供静态 HTML，建议同时配置实际首页 URL。将下方示例替换为自己的站点。仅在服务器能直接请求该地址，并且响应内容与磁盘上 index.html 完全相同时启用。否则默认校验本地入口、静态资源和后端业务接口。

```bash
printf '%s\n' 'https://你的实际域名/index.html' > /var/lib/drawio-cd/site-url
```

### 3. 设置 GitHub 测试仓库

进入 [测试仓库 Environments](https://github.com/iamnotlsp/drawio-agent-api-automation/settings/environments)，创建 `production`，将可部署分支限制为 `main`。需要人工确认时可以加 Required reviewers，完全自动发布则不设审批人。

在该环境下配置五个 Environment secrets。

| 名称 | 内容 |
|---|---|
| SERVER_HOST | SSH 连接使用的域名或公网 IPv4，不带协议或端口 |
| SERVER_PORT | SSH 端口，通常为 22 |
| SERVER_USER | drawio-deploy |
| SERVER_SSH_KEY | 本机专用 Ed25519 私钥完整内容，包括首尾两行 |
| SERVER_KNOWN_HOSTS | SSH 服务器主机公钥记录，用来验证服务器身份 |

通过已经信任的服务器控制台执行下方命令获取主机公钥。输出中不含私钥。

```bash
awk '{print $1, $2}' /etc/ssh/ssh_host_ed25519_key.pub
```

在输出的前面加上与 SERVER_HOST 一致的地址和空格。默认端口使用 `主机地址 ssh-ed25519 公钥内容`，其他端口使用 `[主机地址]:端口 ssh-ed25519 公钥内容`。主机密钥变更时先从云控制台核实。

如果已安装并登录 GitHub CLI，可在 PowerShell 中直接将私钥送入指定的 GitHub Secret，不在终端打印。

```powershell
Get-Content -Raw -LiteralPath "$HOME\.ssh\drawio_cd_ed25519" |
  gh secret set SERVER_SSH_KEY --env production --repo iamnotlsp/drawio-agent-api-automation
```

保留原 CI 的 `DRAWIO_AGENT_CHECKOUT_TOKEN`，它需要读取应用仓库 Contents，既用于检出指定提交，也用于确认应用 main 最新提交。若之前轮换过百炼密钥，请确认 CI 的 `DASHSCOPE_API_KEY` 已单独更新。线上绘图密钥依然来自服务器 `.env`。

### 4. 按顺序启用流水线

1. 先更新测试仓库的 main，包含工作流、conftest.py、scripts、deployment、checks 和 .gitattributes。保持 `DRAWIO_CD_ENABLED` 未设置或为 false。
2. 再更新应用仓库 main 的 `.github/workflows/drawio-api-regression.yml`，它会传入 `drawio_sha` 和 `release=true`。把计划上线的代码一起提交，未提交的本机修复不会进入发布包。
3. 先跑一轮仅打包，查看 Actions 的 `Package tested DrawIOAgent and React locally` 和 Summary。确认生成的文件位于 `E:\DrawIOAgent-Releases\git-<完整提交号>-<运行编号>-<重跑次数>\`。目录可通过测试仓库变量 `DRAWIO_RELEASE_ROOT` 调整，必须在工作区之外。
4. 确认服务器接收端和五个 Secret 已配置，在[测试仓库 Actions Variables](https://github.com/iamnotlsp/drawio-agent-api-automation/settings/variables/actions) 添加仓库变量 `DRAWIO_CD_ENABLED=true`。下一次应用 main 推送会自动发布。也可以手动运行测试工作流，填入应用 main 最新完整 SHA 并勾选 release。该操作会重新执行回归并产生模型费用。
5. 首次启用建议选低流量时段。确认 Actions 的 `Deploy DrawIOAgent and React` 显示 `Deployment verified`，再在浏览器验证画布、绘图和拼团。切换单个容器时会有短暂中断。

## 触发和质量门禁

- 应用测试工作流使用带 `drawio-api` 标签的 Windows x64 Runner。确保它在线，Docker Desktop 已启动，Node 22 可由 setup-node 获取，Python 3.11+ 已安装，且 Windows OpenSSH 客户端可用。打包和发布必须使用同一台 Runner。仅让可信分支和维护者使用该 Runner。
- 应用提交在测试仓库 main 上运行时，必须至少有 58 条接口测试和 10 道 Agent 题，选中的用例全部通过。跳过、漏跑、失败均拦截。Python 结构校验决定评测断言，LLM 的执行和图表评分仍用于观察。报告可在失败时发布，报告生成成功不等于生产放行。
- 测试仓库自身推送、留空 SHA 的本机回归、普通手动回归均不会部署。生产任务会再次核对应用 main 当前提交，旧提交自动跳过。要求当前 run、attempt、Runner 和发布包摘要一致。失败后要重跑请用 **Re-run all jobs**。
- 每份包包含 drawio-agent.tar.gz、drawio-web.zip、release.json 和 SHA256SUMS。包留在本机，不上传到公开 GitHub Artifacts。服务器验证文件、镜像版本、镜像层和网页资源后才切换。
- 旧的和新的图形配置接口、额度账户查询均需返回业务码 0000。新后端就绪后才原子替换 index.html。静态资源使用内容哈希文件名，保留旧资源让旧页面继续工作。验证不触发真实模型消费。

## 故障恢复与停用

如果更新后的应用启动失败、接口异常或新首页校验失败，接收程序会自动恢复原 Compose 补充文件和网页入口，并重新启动旧镜像。即使回滚成功，此次发布任务仍显示失败。主机中断或回滚未完成时，`/var/lib/drawio-cd/pending` 会保留。下一次发布请求会先恢复并停止，供人工确认。

在云服务器用 root 手动恢复上一版或继续中断的回滚，执行以下命令。

```bash
/usr/local/sbin/drawio-deploy --rollback
docker inspect drawio-agent --format '{{.Config.Image}} {{.State.Status}}'
```

版本记录保存在 `/var/lib/drawio-cd`。回退只涉及绘图容器、Compose 补充文件和前端入口，不回退数据库、拼团或密钥。数据库变更需单独做好兼容迁移和备份。回滚依赖旧镜像及旧静态资源，禁止直接全局清理 Docker。请监控服务器镜像和本机发布目录的磁盘占用。手工变更生产镜像后应先核对 current 记录和真实线上状态。

把仓库变量 `DRAWIO_CD_ENABLED` 改成 `false` 可停用后续发布。紧急撤权时移除专用账号的授权公钥及 GitHub 对应 Secret，另行核查正在执行的任务。

## 离线验证

在测试仓库根目录执行下面的命令即可在 Linux 容器运行独立的部署和回滚测试，无需宿主 Docker 套接字和线上凭据。

```powershell
docker run --rm --network none -v "${PWD}:/src:ro" -w /src python:3.13-slim python3 -B checks/release_checks.py
```
