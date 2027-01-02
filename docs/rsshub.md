# RSSHub

`playbooks/rsshub.yaml` 部署 RSSHub 和 Redis 到 sg1。镜像跟随官方
`diygod/rsshub:chromium-bundled` 与 `redis:alpine` 浮动稳定标签。

2027-01-02 从已停更的 Docker Hub `browserless/chrome` 独立服务迁移为
RSSHub 官方 bundled Chromium 镜像。浏览器由 RSSHub 的 Patchright 本地
启动，不再需要 `PLAYWRIGHT_WS_ENDPOINT`、独立浏览器服务或额外 token。
官方 [Docker Compose](https://github.com/DIYgod/RSSHub/blob/master/docker-compose.yml)
明确支持这一方式。Redis 缓存、现有访问密钥与 Zaobao 路由启动脚本保持不变。
只在远端 WS 模式可用的可选重试路径不属于本地 Chromium 模式。

升级前记录正在运行的镜像 ID，保留回滚镜像和 Compose 配置；需要备份 Redis 时
先执行一致性 RDB 保存并验证 `redis-check-rdb`。升级后 playbook 会验证
Redis 版本、RSSHub HTTP health、内置 Chromium 的实际 JavaScript 渲染。
浏览器测试只使用合成页面，不抓取外部网站。
