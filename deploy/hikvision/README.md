# 一键报警无人值守

工作台在「技术部工单 → 一键报警无人值守」展示最近一次成功的设备状态、未录制清单和离线事件历史。采集端默认每 2 分钟运行一次。单项查询失败时保留上次数据，事件需由平台返回「在线」才记为已恢复。

工作台每两小时从已配置的一键报警企业微盘目录核对最新一期台账。仅纳入「全量」I 列结果判定为「已安装」的学校点位。学校名称、其他名称、设备 IP 和资源编码只用于匹配。存在冲突或无匹配的设备不会进入统计、明细、Excel 或企业微信提醒。台账更新后，巡检总数由下一轮成功采集重新计算。

## Windows 现场电脑接入

当云服务器无法访问海康内网时，将 Windows 安装程序交给能访问平台和正式工作台的现场电脑。安装包内含完整的便携运行环境。首次输入海康网页登录信息，使用「一键报警无人值守 → 采集端」生成的接入码绑定工作台。接入码仅能绑定一台电脑，使用后失效，未使用时有效期为 14 天。

采集电脑使用当前 Windows 用户的任务计划程序或用户登录启动项。网页登录凭据和会话由 Windows DPAPI 保护。只提交监控点状态、编码设备状态和未录制清单。数据通过工作台专用 HTTPS 接口上传，重复提交按序号去重。网络中断时，电脑保留待上传记录，并在恢复后依序上传。工作台可撤销接入授权。

Windows 安装程序与构建说明见 [windows/README.md](windows/README.md)。

## 云服务器可直连海康时的接入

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

有技术部工单汇总权限的人员可查看巡检。工作台管理员和技术部工单牵头人可从已授权使用技术部工单的公司通讯录中添加巡检参与人员。只有新增离线事件会生成提醒，通知列出当轮视频监控点离线、录像机设备离线和未录制三项数字。平台采集登记首批历史异常，已有离线持续出现时仅更新已登记事件。

### 学校明细和平台时长

工作台按「全量」已安装点位的三类 IP 归并巡检事件，同名点位分开。Excel 第一张「巡检明细」与页面共用查询条件，导出所有匹配页。其余工作表保留逐设备记录及工单信息。

首次发现时间使用平台状态变更时间 `chgTimeStr`，同一点位取本次离线设备中最早的有效值。平台没有返回时显示“—”。工作台本地登记时间只用于审计。持续时间使用平台返回的 `statusDurationTime` 原文。同一设备状态发生变化后不沿用原时长。旧客户端没有上报时长时，仅保留同 IP、同资源编码、同状态的最后一次平台原值及其采集时间，缺失时留空。

已安装的 Windows 采集器无需重装。在现场电脑上先备份正在使用的 `%LOCALAPPDATA%\Jucheng\Hikvision\runtime-*\collector.mjs`，用本目录下的 `collector.mjs` 替换。下次巡检自动读取新脚本，保留现有工作台绑定。原版 Windows 主程序只转发固定字段，脚本使用兼容格式 `collectedAt|statusDurationTime|chgTimeStr`，新主程序分字段上报。先更新工作台后端再替换脚本。
