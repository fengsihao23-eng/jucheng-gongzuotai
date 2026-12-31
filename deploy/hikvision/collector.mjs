import fs from "node:fs/promises";
import path from "node:path";
import { chromium, request } from "playwright";

const pageSize = 100;
const pageBatchSize = 2;
const commonForm = {
  treeCode: "region", resOrgId: "root000000", includeSubNode: "1",
  name: "", ip: "", status: "", ntpStatus: "", statusDuration: "", sortBy: "resourceName:asc",
};
const cameraForm = {
  ...commonForm, recordStatus: "", videostreamState: "", cascadeType: "", pointType: "",
  whiteStatus: "", externalEncodeType: "0", indexCode: "", collectType: "",
};
const camera = {
  route: "/nms/ui/v1/cameraService/cameras", referer: "/nms/views/coms/camera/online", form: cameraForm,
};
const feeds = {
  camera,
  encoder: {
    route: "/nms/ui/v1/encodeService/encodes", referer: "/nms/views/coms/encode/list",
    form: { ...commonForm, diskStatus: "", treatyType: "", deviceCode: "", passwordStrength: "" },
  },
  unrecorded: { ...camera, form: { ...cameraForm, status: "1", recordStatus: "0" } },
};

class WebError extends Error {}
class SessionExpired extends WebError {}
class LoginAttention extends WebError {}

async function readJson(filename) {
  try {
    return JSON.parse(await fs.readFile(filename, "utf8"));
  } catch (error) {
    if (error.code === "ENOENT" || error instanceof SyntaxError) return null;
    throw error;
  }
}

async function privateJson(filename, contents) {
  const temporary = `${filename}.${process.pid}.tmp`;
  try {
    await fs.writeFile(temporary, JSON.stringify(contents), { mode: 0o600 });
    await fs.rename(temporary, filename);
  } finally {
    await fs.rm(temporary, { force: true });
  }
}

function scalar(value) {
  return typeof value === "string" || typeof value === "number" ? String(value).trim() : "";
}

function asset(row) {
  return {
    code: scalar(row.indexCode), name: scalar(row.resourceName).slice(0, 300),
    region: (scalar(row.fullOrgPath) || scalar(row.orgName)).slice(0, 400),
    ip: (scalar(row.resourceIp) || scalar(row.complexIp)).slice(0, 100), online: scalar(row.status).slice(0, 16),
    recording: scalar(row.recordStatus).slice(0, 16), collectedAt: scalar(row.collectTime).slice(0, 80),
    statusDurationTime: scalar(row.statusDurationTime).slice(0, 64),
    chgTimeStr: (scalar(row.chgTimeStr) || scalar(row.statusUpdateTime)).slice(0, 48),
  };
}

async function readPage(client, spec, origin, number, size) {
  const headers = { origin, referer: origin + spec.referer, "x-requested-with": "XMLHttpRequest" };
  let response;
  try {
    response = await client.post(spec.route, {
      form: { ...spec.form, pageNo: String(number), pageSize: String(size) }, headers,
      maxRedirects: 0, timeout: 9000,
    });
  } catch {
    throw new WebError("网页查询超时或连接中断。");
  }
  try {
    const status = response.status();
    if (status === 401 || status === 403 || (status >= 300 && status < 400)) {
      throw new SessionExpired("网页登录会话已失效或访问被拒绝。");
    }
    if (status !== 200) throw new WebError(`网页查询返回 HTTP ${status}。`);
    if (response.headers()["content-type"]?.includes("text/html")) {
      throw new SessionExpired("网页返回了登录页，需重新登录。");
    }
    let result;
    try {
      result = await response.json();
    } catch {
      throw new WebError("网页查询结果无法解析。");
    }
    const code = scalar(result?.code);
    if (code !== "0") {
      const detail = scalar(result?.msg) || scalar(result?.message) || scalar(result?.error);
      throw new WebError(`网页查询失败${detail ? `：${detail}` : `（返回码 ${code}）`}，请检查平台权限和视频网管服务。`);
    }
    const data = result.data;
    if (!data || !Number.isSafeInteger(data.total) || data.total < 0 || data.pageNo !== number
      || !Number.isSafeInteger(data.pageSize) || data.pageSize < 1 || !Array.isArray(data.list)) {
      throw new WebError("网页查询返回的分页格式发生变化。");
    }
    const records = data.list.map(asset);
    if (records.some(row => !row.code || row.code.length > 160)) throw new WebError("网页查询结果中有资源缺少有效唯一编码。");
    if (spec.form.recordStatus === "0" && records.some(row => row.online !== "1" || row.recording !== "0")) {
      throw new WebError("录制状态筛选结果与页面条件不一致。");
    }
    return { total: data.total, size: data.pageSize, records };
  } finally {
    await response.dispose();
  }
}

async function readFeed(client, spec, origin) {
  const startedAt = Date.now();
  const first = await readPage(client, spec, origin, 1, pageSize);
  const expectedPages = Math.max(1, Math.ceil(first.total / first.size));
  const assets = new Map(first.records.map(row => [row.code, row]));
  let seen = first.records.length;
  for (let next = 2; next <= expectedPages; next += pageBatchSize) {
    if (Date.now() - startedAt >= 45000) throw new WebError("网页分页读取超时，将在下轮重试。");
    const numbers = [next, next + 1].filter(number => number <= expectedPages);
    const pages = await Promise.all(numbers.map(number => readPage(client, spec, origin, number, first.size)));
    for (const page of pages) {
      if (page.total !== first.total || page.size !== first.size || !page.records.length) {
        throw new WebError("网页查询期间分页发生变化，将在下轮重试。");
      }
      seen += page.records.length;
      for (const row of page.records) assets.set(row.code, row);
    }
  }
  if (seen !== first.total || assets.size !== first.total) {
    throw new WebError("网页分页存在缺失或重复资源，将在下轮重试。");
  }
  return [...assets.values()];
}

async function readAll(client, portal) {
  const attempts = Object.entries(feeds).map(async ([name, spec]) => {
    try {
      return [name, { records: await readFeed(client, spec, portal.origin) }];
    } catch (error) {
      return [name, {
        error: error instanceof WebError ? error.message : "读取网页巡检数据失败。",
        expired: error instanceof SessionExpired,
      }];
    }
  });
  return Object.fromEntries(await Promise.all(attempts));
}

async function signIn(portal, settings) {
  if (!settings.account || !settings.password) throw new LoginAttention("服务器缺少海康网页登录凭据。");
  const browser = await chromium.launch({ headless: true, timeout: 10000 });
  try {
    const context = await browser.newContext({ serviceWorkers: "block", locale: "zh-CN" });
    await context.route("**/*", route => {
      const address = new URL(route.request().url());
      return address.origin === portal.origin ? route.continue() : route.abort();
    });
    const page = await context.newPage();
    try {
      await page.goto(portal.href, { waitUntil: "domcontentloaded", timeout: 9000 });
    } catch {
      throw new WebError("服务器暂时无法访问海康网页登录入口。");
    }
    if (new URL(page.url()).origin !== portal.origin) {
      throw new LoginAttention("登录入口已变更，请重新核对网页地址。");
    }
    const account = page.getByPlaceholder(/^(请输入用户名|Please enter user name)$/);
    const password = page.getByPlaceholder(/^(请输入密码|Enter password)$/);
    const verification = page.getByPlaceholder(/请输入验证码|Verification code/i);
    if (await verification.filter({ visible: true }).count()) {
      throw new LoginAttention("平台登录需要人工验证码，请联系值班人员处理。");
    }
    try {
      await account.fill(settings.account, { timeout: 4500 });
      await password.fill(settings.password, { timeout: 4500 });
      await page.getByRole("button", { name: /^(登录|Login)$/ }).click({ timeout: 4500 });
    } catch {
      throw new LoginAttention("网页登录表单发生变化，请在浏览器核对登录页面。");
    }
    try {
      await page.waitForURL(url => url.origin === portal.origin && url.pathname.startsWith("/portal/ui/index"), {
        timeout: 12000,
      });
    } catch {
      throw new LoginAttention("平台未完成登录，请核对服务器上配置的网页登录凭据。");
    }
    // The video network page establishes the NMS cookie for subsequent web queries.
    const nms = await context.newPage();
    await nms.goto(portal.origin + camera.referer, { waitUntil: "domcontentloaded", timeout: 10000 });
    const state = await context.storageState();
    if (!state.cookies.some(cookie => cookie.domain === portal.hostname && cookie.path.startsWith("/nms"))) {
      throw new LoginAttention("已进入平台，视频监测会话未建立。请核对网页账号的网络管理权限。");
    }
    return state;
  } finally {
    await browser.close();
  }
}

function errorsForAll(message) {
  return Object.fromEntries(Object.keys(feeds).map(name => [name, { error: message }]));
}

async function collect(settings, storage) {
  const portal = new URL(settings.portal_url);
  const service = portal.searchParams.get("service");
  const privateIPv4 = /^(10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.)[0-9.]+$/;
  const permittedHttp = settings.allow_http === true && privateIPv4.test(portal.hostname);
  if (!(portal.protocol === "https:" || portal.protocol === "http:" && permittedHttp) || portal.username || portal.password
    || portal.pathname !== "/portal/ui/login" || (service && new URL(service).origin !== portal.origin)) {
    return errorsForAll("网页登录地址或回跳地址与配置不符。");
  }
  const saved = await storage.read("session");
  if (saved?.origin === portal.origin && saved.state) {
    let result;
    try {
      result = await withSession(portal, settings, storage, saved.state);
    } catch {
      result = null;
    }
    if (result && (Object.values(result).some(feed => feed.records) || Object.values(result).some(feed => !feed.error))) return result;
    await storage.write("session", null);
    await storage.write("login-attention", null);
  }

  const attention = await storage.read("login-attention");
  if (attention?.origin === portal.origin) return errorsForAll(attention.message);
  try {
    const state = await signIn(portal, settings);
    return await withSession(portal, settings, storage, state);
  } catch (error) {
    if (error instanceof LoginAttention) {
      await storage.write("login-attention", { origin: portal.origin, message: error.message });
      return errorsForAll(error.message);
    }
    if (error instanceof WebError) return errorsForAll(error.message);
    return errorsForAll("暂时无法续接网页登录，请检查内网和平台状态。");
  }
}

async function withSession(portal, settings, storage, state) {
  const routingHeaders = Object.fromEntries(["platformid", "tenantid"].flatMap(key =>
    typeof settings.web_headers?.[key] === "string" ? [[key, settings.web_headers[key]]] : []));
  const client = await request.newContext({
    baseURL: portal.origin, storageState: state,
    extraHTTPHeaders: routingHeaders,
  });
  try {
    const result = await readAll(client, portal);
    if (Object.values(result).some(feed => feed.records)) {
      const current = await client.storageState();
      const scoped = {
        cookies: current.cookies.filter(cookie => cookie.domain === portal.hostname), origins: [],
      };
      await storage.write("session", { origin: portal.origin, state: scoped });
    }
    return result;
  } finally {
    await client.dispose();
  }
}

process.umask(0o077);
let input = "";
process.stdin.setEncoding("utf8");
for await (const chunk of process.stdin) input += chunk;
if (process.argv[2] === "--stdio-state") {
  // The Windows host protects this state with the current user's DPAPI key.
  let state = {};
  let result;
  try {
    const payload = JSON.parse(input);
    state = payload.state || {};
    const storage = {
      read: async name => state[name],
      write: async (name, value) => { state[name] = value; },
    };
    result = await collect(payload.settings, storage);
    // Older Windows hosts drop unknown fields. Keep the timestamp first and
    // preserve the original collector's 80-character limit on the wire.
    if (!payload.supportsStatusChangeTime) {
      for (const feed of Object.values(result)) {
        for (const device of feed.records || []) {
          if (!device.statusDurationTime && !device.chgTimeStr) continue;
          const values = [device.collectedAt, device.statusDurationTime, device.chgTimeStr];
          if (values.join("|").length > 80) values.pop();
          if (values.join("|").length <= 80) device.collectedAt = values.join("|");
        }
      }
    }
  } catch {
    result = errorsForAll("网页巡检程序遇到错误，请检查巡检电脑。");
  }
  process.stdout.write(JSON.stringify({ results: result, state }));
} else {
  const root = process.argv[2];
  const storage = {
    read: name => readJson(path.join(root, name + ".json")),
    write: (name, value) => privateJson(path.join(root, name + ".json"), value),
  };
  try {
    const data = await collect(JSON.parse(input), storage);
    process.stdout.write(JSON.stringify(data));
  } catch {
    process.stdout.write(JSON.stringify(errorsForAll("网页巡检程序遇到错误，请检查本机日志和浏览器。")));
  }
}
