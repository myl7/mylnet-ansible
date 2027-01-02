# cityu-gpu

GPU 监控面板,覆盖两台 cityu 服务器(cs11369a 4× RTX A6000,cs659b 2× RTX PRO 5000
Blackwell)。回答两个问题:现在哪张卡空闲;不空闲的卡被谁占用。

`playbooks/cityu-gpu.yaml` 部署,旋钮都在 playbook 的 `vars` 和
`inventories/host_vars/sg1.yaml`。

## 架构

- cityu 两台各跑一个 `nvitop-exporter` systemd 服务,绑 tailnet 地址
  :8000;sg1 跑 Prometheus + Grafana compose 栈,nginx 站点
  `cityu-gpu.myl.moe` 纯反代到 Grafana,公网只暴露这一个入口。
- Prometheus 评估 recording rule `gpu_idle`(规则文件随 playbook 部署):
  空闲的卡才有序列,值是该卡已用显存 MiB。空闲判定在此单点定义,面板的
  空闲数与下文 Agent query 共用。
- 认证在 Grafana 自己的登录页:共享 viewer 账号 `cityu`(密码存 secrets,
  首次建号时由 playbook 写入),会话 cookie 默认 30 天。

边界:Mylnet 与 CityU 两个管理域,sg1 通过 `host_vars/sg1.yaml` 里的字面量
`cityu_gpu_exporters`(host → tailnet IP)抓取 exporter,不做跨组 hostvars
引用,同 cityu-print 的 socks 端点先例。

## 先决(手动)

- DNS:Cloudflare 里 `cityu-gpu.myl.moe` A 记录指向 sg1 公网 IP,proxied。
- secrets:`secrets.yaml` 的 `cityu_gpu_grafana_admin_password`(Grafana 管理员)
  与 `cityu_gpu_panel_password`(共享 viewer 账号 `cityu` 的登录密码,只在
  playbook 首次建号时写入)。轮换密码在 Grafana 里用 admin 改,不要重跑 playbook 期望它生效;改密的 admin API 会吊销该用户全部会话,
  所以 playbook 只在建号时调用一次。
- sg1 能达两台 exporter 的 tailnet 地址(tailnet ACL 需放行 sg1 到两台的 8000)。
  2026-10-26 时现有规则已放行 sg1 访问两台的全部端口。

## Operations

- 部署/升级:`ansible-playbook playbooks/cityu-gpu.yaml`。Grafana 因 13.3.0 的插件加载缺陷固定在仍受支持的 `grafana/grafana:13.2` 分支(见 Quirks),跟随 13.2.x 补丁,上游修复后改回 `latest`。playbook 检查 Grafana 至少 13.2.9、Prometheus 至少 3.17.0 (2026-12 的安全修复)。升级前如需回滚凭据,先在 sg1 `docker image inspect --format '{{.Id}}' <image>` 记下当前 ID。
- exporter 升级:pip 固定 `state: present`,升级手动执行
  `sudo /opt/nvitop-exporter/bin/pip install -U nvitop-exporter && sudo systemctl restart nvitop-exporter`。
- 改面板:改 dashboard JSON 后 Grafana 的 file provider 每 10s 热加载,通常
  不需要重跑 playbook。想用官方 nvitop 面板,在 Grafana UI 按 dashboard ID
  22589 手动导入。

## Agent query

Agent 或任何脚本可以从公网直接查询空闲 GPU,复用面板的 Grafana 登录做
basic auth,不新增接口与服务。dashboard 底部「Agent 查询」面板有一段面向
Agent 的完整指令(凭证准备指引、跨平台 Python 轮询脚本、等待空闲卡与
CUDA_VISIBLE_DEVICES 用法、出错条款;内容较长,面板内滚动),点「复制」
按钮整段发给你的 Agent。复制块里的命令和脚本不带任何凭证,凭证由 Agent
从 `~/.netrc` 读取;很多 Agent(实测 Claude Desktop)的凭证规则禁止把密码
写进命令行,原版 `curl -u "USER:PASSWORD"` 会被直接拒绝执行。给 Agent 的
机器一次性准备(chmod 600):

```sh
echo 'machine cityu-gpu.myl.moe login cityu password <面板登录密码>' >> ~/.netrc
chmod 600 ~/.netrc
```

查询本体(人也可以直接跑,`-n` 与 `-u "cityu:$CITYU_GPU_PASSWORD"` 等价):

```sh
curl -s -n 'https://cityu-gpu.myl.moe/api/datasources/proxy/uid/prometheus/api/v1/query?query=count(gpu_idle)%20or%20vector(0)'
```

Grafana 把这条 datasource proxy 路由代理给内部 Prometheus。查询要 URL 编码
(空格 `%20`,`<` 是 `%3C`)。常用三个:

| 问题 | 查询 |
|---|---|
| 空闲 GPU 数 | `count(gpu_idle) or vector(0)` |
| 哪些卡空闲 | `gpu_idle` |
| 总卡数 | `count(gpu_memory_total_MiB)` |

响应是 Prometheus 原生 JSON。空闲数取 `data.result[0].value[1]`;逐卡明细
一条序列一张卡,hostname 和 index 是序列 `metric` 对象里的标签(JSON 路径
`.metric.hostname` / `.metric.index`):

```sh
curl -s -n 'https://cityu-gpu.myl.moe/api/datasources/proxy/uid/prometheus/api/v1/query?query=gpu_idle' \
  | jq -r '.data.result[].metric | "\(.hostname) \(.index)"'
```

- 401 是账密错误、密码已轮换或 `~/.netrc` 缺失;轮换面板密码后
  `~/.netrc` 要同步改。
- 数据最多约 2 秒旧(exporter 1s 采集,Prometheus 1s 抓取)。

## Quirks

- 不用 nginx basic auth:面板 5 秒自动刷新时,浏览器(尤其 iOS Safari)会对
  XHR 反复弹出 basic auth 输入框,完全无法使用。Grafana 原生登录发会话
  cookie,刷新无感。
- Grafana 开着 `GF_PANELS_DISABLE_SANITIZE_HTML=true`,否则「Agent 查询」面板
  复制按钮的内联 onclick 会被 sanitizer 剥掉。能编辑 dashboard 的只有 admin
  (共享账号是 Viewer),未净化 HTML 的注入面等同 admin 本身。
- Grafana 13.3.0(2026-11-04 时的 latest)前端无法导入 datasource 插件:面板报 "Could not load plugin" / "An unexpected error happened",全部数据面板空。在干净实例上只用一个 prometheus datasource + 本 dashboard 即可复现,与本栈配置无关;其后台插件安装器还会把 grafana.com 上的新版插件落进 `/var/lib/grafana/plugins` 加剧版本错配。因此 image 固定在 `grafana/grafana:13.2`,跟随 13.2.x 补丁:13.2.6 于 2026-11-10 发布,含与 13.3.1 相同的六个 CVE 修复,Grafana 对 13.2 的补丁支持到 2027-05-18。再升级到 13.3 时,先手动清掉 sg1 的 `/srv/cityu-gpu/grafana/data/plugins` 并在浏览器实测面板有数后再收工。
- 表格面板多查询合并后,值列的原始字段名是 `Value #A` 形态,organize
  transform 必须按这个键名改名,否则列头不可读(测试有回归断言)。

- 其中一台的 127.0.0.1:8000 已被别的服务占用;exporter 绑 tailnet 地址,
  不冲突。playbook 的端口检查只看 tailnet 地址上的绑定。
- 个别 GPU 进程的 SM 采样返回不可用(NVML 对部分进程不给计算采样),面板上
  SM 列显示空属正常;显存归因不受影响,同同学面板的「不可用」标注。
- 监控数据(含进程命令行指标)落在 sg1;公网面板要求 Grafana 登录(匿名
  访问关闭),metrics 端点只在 tailnet 内。
- 通知(空闲邮件、可订阅列表)是后续单独的工作,现在未部署。secrets 里的
  `system_smtp_*`(Mailgun)届时可直接复用。

## Manual cleanup scope

按仓库约定 playbook 只做 provisioning。若将来下线此功能,删除
`playbooks/cityu-gpu.yaml`、`playbooks/templates/cityu-gpu/`、
`playbooks/files/cityu-gpu/`、`tests/test_cityu_gpu_template.py`、本文档,以及
`host_vars/sg1.yaml` 的 `cityu_gpu_*` 段后,在各主机手动清理:

```sh
# cityu 两台
sudo systemctl disable --now nvitop-exporter
sudo rm -rf /etc/systemd/system/nvitop-exporter.service /etc/systemd/system/nvitop-exporter.service.d /opt/nvitop-exporter
sudo userdel nvitop-exporter

# sg1
docker compose --project-directory /opt/stacks/cityu-gpu down
sudo rm -rf /opt/stacks/cityu-gpu /srv/cityu-gpu
sudo rm -f /etc/nginx/sites-enabled/cityu-gpu /etc/nginx/sites-available/cityu-gpu
sudo nginx -t && sudo nginx -s reload
```

## Exporter network metric lifecycle

Provisioning installs `nvitop-exporter` from the `myl7/nvitop` fork at
commit `19281de69266eff3d612ff36882a6703942e2d7d`, using the
`nvitop-exporter` subdirectory of the commit archive. No installed source
files are patched by Ansible. The fork removes Gauge labels for network
interfaces absent from the latest complete snapshot; failed collection
preserves the previous series. Track upstream PR #239 before retiring the
fork pin. To roll back, install the previously verified package or commit
and restart only `nvitop-exporter`.

Exporter output goes to `/var/log/nvitop-exporter/exporter.log`, independent
of the host journal. The logrotate rule retains two compressed rotations
and rotates when the file exceeds 1 MiB **when logrotate runs**; this is not
a hard instantaneous size cap. Check that the host's logrotate timer is
active. Do not leave temporary overrides that discard stdout/stderr in place.

After changing exporter code, restart that service and verify its `/metrics`
latency, current interface labels, GPU metrics, and Prometheus target health.
This does not require restarting GPU jobs or changing Prometheus settings.
