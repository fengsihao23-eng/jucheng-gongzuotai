# 海康视频巡检

工作台在「技术部工单 → 海康视频巡检」展示最近一次成功的设备状态、在线且未录制清单和离线事件历史。正式环境的计划任务每 2 分钟运行一次。单项查询失败时保留上次数据，事件需由平台返回「在线」才记为已恢复。

## 正式服务器接入

生产服务器需要能访问海康登录页及同源的网络管理查询。对只开放内网的站点，可由现场管理员通过企业专线、站点 VPN 或已授权的内网服务器提供专用路径。使用外网地址时采用证书可验证的 HTTPS。已经接入专网的私有 IPv4 可沿用原站点的 HTTP 登录，配置 `allow_http` 为 `true`。

由管理员在生产机建立 `/etc/jucheng-hikvision/portal.json`，文件权限为 `0600`。配置包含 `portal_url`、`account`、`password`。如站点使用租户或平台标识，可在 `web_headers` 中填写已核对的 `tenantid` 和 `platformid`。登录凭据、浏览器会话和现场数据通过服务器独立保存。

部署后在生产机执行以下命令。开发机无需配置现场账号。

```sh
cd /opt/jucheng/deploy
install -d -m 0700 /etc/jucheng-hikvision /var/lib/jucheng-hikvision
docker build -t jucheng-hikvision-collector:local hikvision
collector_uid=$(docker run --rm --network none --entrypoint id jucheng-hikvision-collector:local -u)
collector_gid=$(docker run --rm --network none --entrypoint id jucheng-hikvision-collector:local -g)
install -d -o "$collector_uid" -g "$collector_gid" -m 0700 /var/lib/jucheng-hikvision/session
install -m 0644 hikvision/jucheng-hikvision.{service,timer} /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now jucheng-hikvision.timer
systemctl start jucheng-hikvision.service
```

首次连接和后续轮询可在「巡检状态」核验。密码更新后，替换配置并清理 `/var/lib/jucheng-hikvision/session/` 中的 `session.json` 和 `login-attention.json`，然后启动一次服务。

## 企微提醒

有技术部工单汇总权限的人员可查看巡检。工作台管理员和技术部工单牵头人可从已授权使用技术部工单的公司通讯录中添加巡检参与人员。只有新增离线事件会生成提醒，通知列出当轮视频监控点离线、录像机设备离线和在线未录制三项数字。平台采集登记首批历史异常，已有离线持续出现时仅更新已登记事件。
