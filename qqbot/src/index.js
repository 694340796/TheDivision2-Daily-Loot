import { createServer } from "node:http";
import { mkdir, readFile, rename, writeFile } from "node:fs/promises";
import path from "node:path";
import { timingSafeEqual } from "node:crypto";
import { QQBot } from "@tencent-connect/qqbot-nodejs";

const APP_ID = process.env.QQBOT_APP_ID?.trim();
const APP_SECRET = process.env.QQBOT_APP_SECRET?.trim();
const ADMIN_TOKEN = process.env.QQBOT_ADMIN_TOKEN?.trim();
const PORT = Number.parseInt(process.env.PORT || "8080", 10);
const DATA_DIR = path.resolve(process.env.DATA_DIR || "./data");
const GROUPS_FILE = path.join(DATA_DIR, "groups.json");

if (!APP_ID || !APP_SECRET) {
  throw new Error("Missing required environment variables: QQBOT_APP_ID and QQBOT_APP_SECRET");
}
if (!ADMIN_TOKEN || ADMIN_TOKEN.length < 24) {
  throw new Error("QQBOT_ADMIN_TOKEN is required and must contain at least 24 characters");
}
if (!Number.isInteger(PORT) || PORT < 1 || PORT > 65535) {
  throw new Error("PORT must be a valid TCP port");
}

await mkdir(DATA_DIR, { recursive: true });

const groups = new Map();
let connected = false;
let writeQueue = Promise.resolve();

async function loadGroups() {
  try {
    const raw = await readFile(GROUPS_FILE, "utf8");
    const payload = JSON.parse(raw);
    for (const group of Array.isArray(payload.groups) ? payload.groups : []) {
      if (group && typeof group.group_openid === "string" && group.group_openid) {
        groups.set(group.group_openid, group);
      }
    }
    console.log("Loaded " + groups.size + " saved QQ group(s).");
  } catch (error) {
    if (error.code !== "ENOENT") {
      throw new Error("Unable to read QQ group registry: " + error.message);
    }
    console.log("No QQ group registry found; it will be created after the first group event.");
  }
}

function saveGroups() {
  const snapshot = {
    version: 1,
    updated_at: new Date().toISOString(),
    groups: [...groups.values()].sort((a, b) => a.group_openid.localeCompare(b.group_openid)),
  };
  writeQueue = writeQueue.then(async () => {
    const temporary = GROUPS_FILE + ".tmp";
    await writeFile(temporary, JSON.stringify(snapshot, null, 2) + "\n", "utf8");
    await rename(temporary, GROUPS_FILE);
  });
  return writeQueue;
}

function tokenMatches(request) {
  const supplied = request.headers.authorization || "";
  const expected = "Bearer " + ADMIN_TOKEN;
  const left = Buffer.from(supplied);
  const right = Buffer.from(expected);
  return left.length === right.length && timingSafeEqual(left, right);
}

function sendJson(response, status, value) {
  response.writeHead(status, {
    "Content-Type": "application/json; charset=utf-8",
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
  });
  response.end(JSON.stringify(value));
}

const server = createServer(async (request, response) => {
  const url = new URL(request.url || "/", "http://localhost");

  if (request.method === "GET" && url.pathname === "/health") {
    return sendJson(response, 200, {
      ok: true,
      service: "thedivision2-qqbot",
      gateway_connected: connected,
      discovered_group_count: groups.size,
      time: new Date().toISOString(),
    });
  }

  if (request.method === "GET" && url.pathname === "/api/groups") {
    if (!tokenMatches(request)) {
      return sendJson(response, 401, { ok: false, error: "Unauthorized" });
    }
    return sendJson(response, 200, {
      ok: true,
      count: groups.size,
      groups: [...groups.values()].sort((a, b) => a.group_openid.localeCompare(b.group_openid)),
    });
  }

  return sendJson(response, 404, { ok: false, error: "Not Found" });
});

const bot = new QQBot({
  appId: APP_ID,
  appSecret: APP_SECRET,
  logger: console,
  markdownSupport: false,
});

bot.on("ready", () => {
  connected = true;
  console.log("QQ Gateway connected and ready.");
});

bot.on("resumed", () => {
  connected = true;
  console.log("QQ Gateway session resumed.");
});

bot.on("disconnected", (info) => {
  connected = false;
  console.warn("QQ Gateway disconnected:", JSON.stringify(info));
});

bot.on("error", (error) => {
  console.error("QQ SDK recoverable error:", error);
});

bot.on("message", async (_context, message) => {
  try {
    const isGroup = message.kind === "group" || message.replyTarget?.scope === "group";
    const groupOpenid = message.groupOpenid || (
      message.replyTarget?.scope === "group" ? message.replyTarget.targetId : ""
    );

    if (!isGroup || !groupOpenid) {
      return;
    }

    const now = new Date().toISOString();
    const existing = groups.get(groupOpenid);
    groups.set(groupOpenid, {
      group_openid: groupOpenid,
      first_seen_at: existing?.first_seen_at || now,
      last_seen_at: now,
      status: "active",
    });
    await saveGroups();

    const content = String(message.content || "").trim();
    const command = content.toLowerCase();
    const target = message.replyTarget;

    if (!target || target.scope !== "group" || !target.msgId) {
      return;
    }

    if (command.includes("qq绑定") || command.includes("绑定群聊")) {
      await bot.sendText(
        target,
        "✅ QQ 群聊已自动识别并登记。\\n群标识已保存到机器人服务的数据目录，无需手动填写 QQ_GROUP_OPENID。",
      );
      console.log("Group registration confirmed by command.");
      return;
    }

    if (command.includes("qq测试") || command.includes("qqbot测试")) {
      await bot.sendText(
        target,
        "✅ QQ 官方机器人接入测试成功。\\n群聊事件接收、OpenID 自动发现和被动回复均正常。",
      );
      console.log("Passive group reply test completed.");
      return;
    }

    if (command.includes("qq状态") || command.includes("qqbot状态")) {
      await bot.sendText(
        target,
        "QQ 机器人运行状态：" + (connected ? "在线" : "连接恢复中") +
          "\\n已自动发现群聊：" + groups.size + " 个。",
      );
    }
  } catch (error) {
    console.error("Failed to process QQ message event:", error);
  }
});

server.listen(PORT, "0.0.0.0", () => {
  console.log("QQ bot service HTTP endpoint listening on port " + PORT);
  console.log("Health endpoint: /health");
  console.log("Protected group registry endpoint: /api/groups");
});

let shuttingDown = false;
async function shutdown(signal) {
  if (shuttingDown) return;
  shuttingDown = true;
  console.log("Received " + signal + "; shutting down QQ bot service.");
  connected = false;
  try {
    bot.stop();
  } catch (error) {
    console.error("Error stopping QQ Gateway:", error);
  }
  await new Promise((resolve) => server.close(resolve));
  process.exit(0);
}

process.once("SIGINT", () => void shutdown("SIGINT"));
process.once("SIGTERM", () => void shutdown("SIGTERM"));

await loadGroups();
try {
  await bot.start();
} catch (error) {
  console.error("QQ bot failed to start:", error);
  process.exitCode = 1;
  server.close();
}