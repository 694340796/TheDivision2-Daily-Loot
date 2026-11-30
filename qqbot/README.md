# QQ 官方机器人接入服务

本目录新增个人 QQ 官方机器人群聊接入模块，独立于现有黑盒 Bot 和 GitHub Actions 数据抓取流程。

## 当前已实现

- 使用腾讯 QQ 官方 Node.js SDK：\`@tencent-connect/qqbot-nodejs\`。
- 使用 \`AppID + AppSecret\` 自动获取和刷新 Access Token。
- 通过官方 WebSocket Gateway 持续接收机器人事件，并由 SDK 管理心跳和重连。
- 从群聊消息事件自动提取 \`group_openid\`。
- 自动将发现的群聊写入持久化文件 \`/data/groups.json\`。
- 支持在群里 @机器人发送 \`#qq绑定\`、\`#qq测试\`、\`#qq状态\`，使用有效的入站消息进行被动回复。
- 提供健康检查和受令牌保护的群聊列表接口。
- 不需要手动设置 \`QQ_GROUP_OPENID\`。

## 尚未启用的功能

当前版本只验证 Gateway 接收、群聊自动发现和被动回复。**尚未将每日掉落、服务器维护或原型贮藏箱工作流接入 QQ 定时主动推送。**

QQ 官方消息文档对群聊主动消息和被动回复有不同限制；被动回复必须关联有效的入站消息。必须先在你的机器人账号上实测群聊消息发送权限，再决定是否启用定时发送，不能把被动回复当成无限期定时推送接口。

## 环境要求

- Node.js 20 或更新版本；Docker 部署推荐 Node.js 22。
- QQ 开放平台已创建机器人，并且已成功添加到目标 QQ 群。
- 目标群设置允许机器人接收所需范围的消息。
- 能够持续运行的服务环境（VPS、容器平台等）。GitHub Actions 是短时任务，不适合承载长期 WebSocket Gateway。

## 环境变量

| 变量 | 必填 | 说明 |
|---|---|---|
| \`QQBOT_APP_ID\` | 是 | QQ 机器人 AppID |
| \`QQBOT_APP_SECRET\` | 是 | QQ 机器人 AppSecret |
| \`QQBOT_ADMIN_TOKEN\` | 是 | 管理接口 Bearer Token，至少 24 个字符 |
| \`PORT\` | 否 | HTTP 端口，默认 8080 |
| \`DATA_DIR\` | 否 | 持久化目录，默认 \`./data\`；Docker 默认 \`/data\` |

不要把 AppSecret 或管理令牌提交到 GitHub 仓库。请在部署平台的环境变量/Secret 页面配置。

## 本地运行

在本目录执行：

\`\`\`bash
npm install
cp .env.example .env
\`\`\`

将真实凭证写入本地 \`.env\`（不要提交该文件），然后在当前终端导出变量并运行：

\`\`\`bash
export QQBOT_APP_ID="你的 AppID"
export QQBOT_APP_SECRET="你的 AppSecret"
export QQBOT_ADMIN_TOKEN="至少 24 位的随机管理密钥"
export DATA_DIR="./data"
npm start
\`\`\`

检查服务：

\`\`\`bash
curl http://127.0.0.1:8080/health
\`\`\`

## Docker 部署

在仓库根目录执行：

\`\`\`bash
docker build -t thedivision2-qqbot ./qqbot
docker run -d \\
  --name thedivision2-qqbot \\
  --restart unless-stopped \\
  -p 8080:8080 \\
  -v qqbot-data:/data \\
  -e QQBOT_APP_ID="你的 AppID" \\
  -e QQBOT_APP_SECRET="你的 AppSecret" \\
  -e QQBOT_ADMIN_TOKEN="至少 24 位的随机管理密钥" \\
  thedivision2-qqbot
\`\`\`

务必使用持久化卷 \`qqbot-data:/data\`，否则容器重建后自动发现的群聊列表会丢失。

## 群聊自动发现和验证

1. 确保服务启动日志出现 \`QQ Gateway connected and ready.\`。
2. 在已添加机器人的 QQ 群里 @机器人，发送 \`#qq绑定\`。
3. 机器人应被动回复“群聊已自动识别并登记”。
4. 再发送 \`#qq测试\`，机器人应回复接入测试成功。
5. 发送 \`#qq状态\`，查看当前已发现的群聊数量。
6. 使用管理令牌查看自动发现结果：

\`\`\`bash
curl -H "Authorization: Bearer 你的管理密钥" \\
  http://127.0.0.1:8080/api/groups
\`\`\`

## HTTP 接口

### 健康检查

\`GET /health\`

返回 Gateway 在线状态和已发现群聊数量，不返回 OpenID。

### 群聊列表

\`GET /api/groups\`

请求头：\`Authorization: Bearer <QQBOT_ADMIN_TOKEN>\`

返回服务自动发现的群聊 OpenID。该接口只读，不提供公开写入或消息发送能力。

## 自动发现规则

只要 Gateway 收到目标群的机器人消息事件，服务就会读取事件中的 \`groupOpenid\` 并自动登记。为了立即完成首次发现，请在群里 @机器人发送一次 \`#qq绑定\`。

群聊标识保存在服务的数据卷中，不保存在 GitHub Actions Secrets；未来接入工作流时，由受保护的服务接口读取，不需要手动复制群标识。

## 官方资料

- QQ 官方机器人文档：<https://github.com/tencent-connect/bot-docs>
- 腾讯 QQ 官方 Node.js SDK：<https://github.com/tencent-connect/qqbot-nodejs>
- SDK npm 包：<https://www.npmjs.com/package/@tencent-connect/qqbot-nodejs>
