# GitHub CI 与内网拉取部署

GitHub 是开发主仓库：<https://github.com/Fantastair/FantasyPerf>。开发分支推送到 GitHub，创建 PR，检查通过后合并到 `main`。内网服务器通过出站 HTTPS 定期检查 GitHub，只发布最新 `main` 提交自身通过的 push CI。开发与测试无需连接内网。

## CI

`.github/workflows/ci.yml` 在面向 `main` 的 PR 和 `main` push 上运行：

- `checks`：Node.js 22，单元测试、Python 部署安全检查、esbuild 压缩构建、实际产物 ZIP 解包测试及 Chromium 构建版验收。仅 `main` push 上传 `dist/`，名称为 `fantasyperf-dist-<SHA>-<run_id>-<run_attempt>`，保留 30 天。
- `browser`：Chromium、Firefox、WebKit，每个浏览器两个分片，共六个并行任务。每个托管主机通过锁定的 Playwright 版本安装对应浏览器及系统依赖；`--fully-parallel` 允许单个 spec 内的测试分布到不同分片，各任务内部仍使用一个 worker。
- `verify`：始终执行，只有 `checks` 和所有浏览器分片成功才通过。失败时上传浏览器测试产物，保存七天。

任务运行在 GitHub 托管环境，只有仓库读取权限，不持有内网地址、SSH 密钥或部署凭据。建议在 GitHub Settings → Rules → Rulesets 中保护 `main`：要求 PR、禁止 force push，设置必需检查 `verify`。单维护者仓库应结合自己的审查流程设置批准数量。

## 发布门禁

服务器上的 `fantasyperf-deploy.timer` 每天北京时间凌晨 03:00 检查一次（允许一分钟调度误差），也可通过 SSH 手动触发同一服务，调用独立用户 `fantasyperf-deploy` 下的 `publish.py`。定时器固定使用 `Asia/Shanghai` 时区；重启不会立即补跑，等待下一次凌晨任务：

1. `git ls-remote` 获取 GitHub 最新 `main` SHA，已部署时直接返回，不调用 REST API。
2. 查询该 SHA 对应的 `.github/workflows/ci.yml`、`push`、`main` 运行；仅认本仓库，采用最新运行的当前结果。
3. 整条运行必须已完成且成功，`checks`、六个浏览器分片、`verify` 必须全部存在、完成且成功。失败、取消、跳过、PR 运行均不发布。
4. 从该运行的 [Actions 产物列表](https://docs.github.com/en/rest/actions/artifacts) 选取唯一匹配项。部分重跑时以成功的 `checks` 所属批次定位构建。校验仓库 ID、分支、提交、运行 ID、有效期、大小与 ZIP 的 SHA-256。
5. 在新目录解包，仅接受 `index.html`、`LICENSE`、`src/` 下的入口 JS、主题、样式、带哈希的共享模块和示例模块。拒绝路径穿越、链接、特殊文件、重复或多余条目，压缩前后均限制 32 MiB。服务器不安装 Node.js，不执行仓库中的构建或网页代码。
6. 切换前重新确认运行、批次、产物身份及最新 `main`。原子切换 `/srv/fantasyperf/current`，通过本机 4096 端口逐文件核对内容，包括服务生成的 `version.json`。失败恢复旧版本。

版本保存在 `/srv/fantasyperf/releases/<SHA>-<artifact_id>-<随机后缀>`。旧版 SHA 目录仍可回滚。发布锁防止并发，未通过检查时保持当前版本，绝不回退到源码包。产物过期时重新运行该提交的完整 push CI。连续手动触发沿用两分钟重试间隔和 GitHub 限流冷却。

下载需要仅授予本仓库 Actions 读取权限的 token，保存在 `/etc/fantasyperf/github-read.token`，权限 `root:fantasyperf-deploy 0640`。凭据仅发送给 GitHub API，签名下载地址仅允许指定的 HTTPS 存储域，单独请求且不携带凭据。令牌和签名地址不得进入 Git、CI 或日志。

## 安装与迁移

服务器通过 `ssh 1003` 访问，已有 Nginx（4096 端口）与 `fantasyperf-deploy` 用户。首次安装须自行创建该无登录用户及站点目录，安装 `deploy/nginx.conf` 并校验 Nginx。以下在仓库源码目录执行：

```sh
sudo install -d -m 0755 /usr/local/lib/fantasyperf
sudo install -d -o fantasyperf-deploy -g fantasyperf-deploy -m 0755 /srv/fantasyperf
sudo install -m 0755 deploy/publish.py /usr/local/lib/fantasyperf/publish.py
sudo install -m 0644 deploy/fantasyperf-deploy.service deploy/fantasyperf-deploy.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now fantasyperf-deploy.timer
```

从源码部署迁移时，先确认只读凭据可用，在受控目录备份原脚本，校验新版脚本与审核提交一致后原子替换。既有服务、定时器和 Nginx 配置无需变更。后续构建文件结构变化需同步更新部署白名单和构建测试。

从 Gitea 迁移前备份旧发布脚本及相关 systemd 单元。停用旧 `fantasyperf-github-sync`，将旧单元文件移入备份后 mask，防止 Gitea 主分支反向写回 GitHub。现有 Runner、sudo 白名单和密钥保留；确认它们的使用范围并完成授权后，可单独退役。旧发布任务即使调用新服务，也必须经过 GitHub 门禁。Gitea 服务和仓库数据保留，现有提交作为历史备份，不再接收日常开发 push。服务器不再依赖 Gitea 镜像，直接从 GitHub 拉取已通过的版本。

本地远程：`origin` 指向 GitHub，`gitea` 保留原内网地址。

```sh
git push -u origin <开发分支>
```

迁移 PR 合并后，还需等待合并提交在 `main` 的 push CI 成功，再由凌晨任务或手动触发首次发布；PR CI 成功本身不会触发上线。`deploy/` 是受控安装源，普通网页部署不会更新服务器脚本或单元。运维修改必须单独安装。

## 检查与回滚

```sh
ssh 1003 'systemctl list-timers --all fantasyperf-deploy.timer'
ssh 1003 'sudo journalctl -u fantasyperf-deploy -n 30 --no-pager'
ssh 1003 'sudo systemctl start fantasyperf-deploy'  # 仍然检查所有门禁和重试间隔
ssh 1003 'curl -fsS http://127.0.0.1:4096/version.json'
```

需要保持旧版本时，先停止 timer，再等待或停止正在执行的部署服务，然后原子替换 `current` 指向已验证版本。恢复 timer 后，会在下一次凌晨检查时重新部署最新且 CI 已通过的 `main`；要持续回滚，应提交修复/回退 PR。网络、CI 或下载失败不会切换线上版本；HTTP 校验失败会自动还原。
