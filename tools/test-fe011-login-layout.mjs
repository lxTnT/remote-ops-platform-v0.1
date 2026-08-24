import { createServer } from "node:http";
import { existsSync, readFileSync, statSync } from "node:fs";
import { mkdtemp, rm } from "node:fs/promises";
import { spawn, spawnSync } from "node:child_process";
import { createServer as createTcpServer } from "node:net";
import {
  dirname,
  extname,
  join,
  normalize,
  relative,
  resolve,
} from "node:path";
import { fileURLToPath } from "node:url";
import { tmpdir } from "node:os";

const repoRoot = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const frontendRoot = join(repoRoot, "frontend");
const distRoot = join(frontendRoot, "dist");
const viewports = [
  { width: 1920, height: 1080 },
  { width: 1440, height: 900 },
  { width: 1366, height: 768 },
  { width: 1280, height: 720 },
  { width: 700, height: 720 },
];
const states = {
  "signed-out": {
    title: "登录 · 医院远程运维",
    formSelector: ".signed-out-panel",
    passwordSelector: 'input[type="password"]',
  },
  "first-password": {
    title: "修改密码 · 医院远程运维",
    formSelector: ".signed-out-panel",
    passwordSelector: 'input[type="password"]',
  },
};
const mimeTypes = {
  ".css": "text/css; charset=utf-8",
  ".html": "text/html; charset=utf-8",
  ".js": "text/javascript; charset=utf-8",
  ".json": "application/json; charset=utf-8",
  ".png": "image/png",
  ".svg": "image/svg+xml",
  ".woff": "font/woff",
  ".woff2": "font/woff2",
};

function fail(message) {
  throw new Error(message);
}

function assert(condition, message) {
  if (!condition) fail(message);
}

function runBuild() {
  const result =
    process.platform === "win32"
      ? spawnSync(
          process.env.ComSpec ?? "cmd.exe",
          ["/d", "/s", "/c", "npm.cmd run build"],
          {
            cwd: frontendRoot,
            encoding: "utf8",
            stdio: "inherit",
            windowsHide: true,
          },
        )
      : spawnSync("npm", ["run", "build"], {
          cwd: frontendRoot,
          encoding: "utf8",
          stdio: "inherit",
        });
  assert(result.status === 0, "frontend build failed before rendered gate");
  assert(
    existsSync(join(distRoot, "index.html")),
    "frontend dist/index.html is missing",
  );
}

async function freePort() {
  const server = createTcpServer();
  await new Promise((resolvePromise, rejectPromise) => {
    server.once("error", rejectPromise);
    server.listen(0, "127.0.0.1", resolvePromise);
  });
  const address = server.address();
  const port = typeof address === "object" && address ? address.port : 0;
  await new Promise((resolvePromise) => server.close(resolvePromise));
  assert(port > 0, "unable to allocate a local test port");
  return port;
}

function jsonResponse(response, status, payload, headers = {}) {
  const body = JSON.stringify(payload);
  response.writeHead(status, {
    "Content-Type": "application/json; charset=utf-8",
    "Content-Length": Buffer.byteLength(body),
    ...headers,
  });
  response.end(body);
}

function requestCookie(request, key) {
  const cookies = request.headers.cookie ?? "";
  const match = cookies.match(new RegExp(`(?:^|;\\s*)${key}=([^;]*)`));
  return match?.[1] ?? "";
}

function fixtureUser(state) {
  return {
    id: "fixture-user",
    name: "脱敏测试用户",
    role: state === "authenticated" ? "ADMIN" : "OPERATOR",
    status: "ACTIVE",
    auth_provider: "LOCAL",
    password_change_required: state === "first-password",
  };
}

function serveStatic(request, response, requestUrl, stateCookie) {
  const requestedPath =
    requestUrl.pathname === "/" ? "/index.html" : requestUrl.pathname;
  const candidate = normalize(join(distRoot, requestedPath));
  const rootWithSeparator = `${normalize(distRoot)}${process.platform === "win32" ? "\\" : "/"}`;
  if (!candidate.startsWith(rootWithSeparator) || !existsSync(candidate)) {
    response.writeHead(404);
    response.end("not found");
    return;
  }
  const content = readFileSync(candidate);
  const headers = {
    "Content-Type": mimeTypes[extname(candidate)] ?? "application/octet-stream",
    "Content-Length": content.length,
  };
  if (
    requestUrl.pathname === "/" &&
    requestUrl.searchParams.has("__fe011_state")
  ) {
    headers["Set-Cookie"] =
      `FE011_STATE=${encodeURIComponent(stateCookie)}; Path=/`;
  }
  response.writeHead(200, headers);
  response.end(content);
}

function createFixtureServer(port, stats) {
  return createServer((request, response) => {
    const requestUrl = new URL(request.url ?? "/", `http://127.0.0.1:${port}`);
    const stateCookie = decodeURIComponent(
      requestCookie(request, "FE011_STATE") || "signed-out",
    );
    if (requestUrl.pathname === "/api/v1/auth/me") {
      if (stateCookie === "signed-out") {
        jsonResponse(response, 401, {
          error: {
            code: "AUTHENTICATION_REQUIRED",
            message: "fixture response",
          },
        });
        return;
      }
      jsonResponse(response, 200, fixtureUser(stateCookie));
      return;
    }
    if (
      requestUrl.pathname === "/api/v1/auth/local/login" &&
      request.method === "POST"
    ) {
      stats.loginSubmissions += 1;
      jsonResponse(response, 200, {
        authenticated: true,
        user: fixtureUser("authenticated"),
      });
      return;
    }
    if (
      requestUrl.pathname === "/api/v1/auth/local/change-password" &&
      request.method === "POST"
    ) {
      jsonResponse(response, 200, { changed: true });
      return;
    }
    if (requestUrl.pathname === "/api/v1/hospitals") {
      jsonResponse(response, 200, {
        items: [],
        offset: 0,
        limit: 20,
        total: 0,
      });
      return;
    }
    if (requestUrl.pathname === "/api/v1/leases/mine") {
      jsonResponse(response, 200, {
        items: [],
        offset: 0,
        limit: 50,
        total: 0,
      });
      return;
    }
    if (requestUrl.pathname.startsWith("/api/")) {
      jsonResponse(response, 200, {
        items: [],
        offset: 0,
        limit: 20,
        total: 0,
      });
      return;
    }
    serveStatic(
      request,
      response,
      requestUrl,
      requestUrl.searchParams.get("__fe011_state") ?? stateCookie,
    );
  });
}

async function waitForHttp(url, timeoutMs = 10000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try {
      const response = await fetch(url);
      if (response.ok) return await response.json();
    } catch {
      // The process may still be starting.
    }
    await new Promise((resolvePromise) => setTimeout(resolvePromise, 100));
  }
  fail(`timed out waiting for ${url}`);
}

function edgePath() {
  const candidates = [
    process.env["PROGRAMFILES(X86)"] &&
      join(
        process.env["PROGRAMFILES(X86)"],
        "Microsoft",
        "Edge",
        "Application",
        "msedge.exe",
      ),
    process.env.ProgramFiles &&
      join(
        process.env.ProgramFiles,
        "Microsoft",
        "Edge",
        "Application",
        "msedge.exe",
      ),
    "C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe",
    "C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe",
  ].filter(Boolean);
  const found = candidates.find((candidate) => existsSync(candidate));
  assert(found, "Microsoft Edge is required for the rendered layout gate");
  return found;
}

class CdpClient {
  constructor(webSocketUrl) {
    this.nextId = 1;
    this.pending = new Map();
    this.socket = new WebSocket(webSocketUrl);
    this.socket.addEventListener("message", (event) => {
      const message = JSON.parse(String(event.data));
      if (!message.id) return;
      const pending = this.pending.get(message.id);
      if (!pending) return;
      this.pending.delete(message.id);
      if (message.error) pending.reject(new Error(message.error.message));
      else pending.resolve(message.result);
    });
  }

  async open() {
    await new Promise((resolvePromise, rejectPromise) => {
      const onOpen = () => {
        this.socket.removeEventListener("error", onError);
        resolvePromise();
      };
      const onError = (event) =>
        rejectPromise(
          new Error(`CDP WebSocket error: ${event.message ?? "unknown"}`),
        );
      this.socket.addEventListener("open", onOpen, { once: true });
      this.socket.addEventListener("error", onError, { once: true });
    });
  }

  command(method, params = {}) {
    const id = this.nextId++;
    return new Promise((resolvePromise, rejectPromise) => {
      const timeout = setTimeout(() => {
        this.pending.delete(id);
        rejectPromise(new Error(`CDP command timed out: ${method}`));
      }, 10000);
      this.pending.set(id, {
        resolve: (value) => {
          clearTimeout(timeout);
          resolvePromise(value);
        },
        reject: (error) => {
          clearTimeout(timeout);
          rejectPromise(error);
        },
      });
      this.socket.send(JSON.stringify({ id, method, params }));
    });
  }

  async evaluate(expression) {
    const result = await this.command("Runtime.evaluate", {
      expression,
      awaitPromise: true,
      returnByValue: true,
    });
    if (result.exceptionDetails) {
      throw new Error(
        `browser assertion threw: ${result.exceptionDetails.text ?? "unknown"}`,
      );
    }
    return result.result?.value;
  }

  close() {
    try {
      this.socket.close();
    } catch {
      // The browser process is closed by the caller.
    }
  }
}

async function connectToEdge(cdpPort) {
  const targets = await waitForHttp(`http://127.0.0.1:${cdpPort}/json/list`);
  const target = targets.find(
    (item) => item.type === "page" && item.webSocketDebuggerUrl,
  );
  assert(target, "Edge did not expose a page target");
  const cdp = new CdpClient(target.webSocketDebuggerUrl);
  await cdp.open();
  await cdp.command("Page.enable");
  await cdp.command("Runtime.enable");
  return cdp;
}

async function waitForSelector(cdp, selector) {
  const deadline = Date.now() + 10000;
  while (Date.now() < deadline) {
    const found = await cdp.evaluate(
      `Boolean(document.querySelector(${JSON.stringify(selector)}))`,
    );
    if (found) return;
    await new Promise((resolvePromise) => setTimeout(resolvePromise, 100));
  }
  fail(`timed out waiting for selector ${selector}`);
}

async function setViewport(cdp, viewport) {
  await cdp.command("Emulation.setDeviceMetricsOverride", {
    width: viewport.width,
    height: viewport.height,
    deviceScaleFactor: 1,
    mobile: false,
  });
}

async function navigate(cdp, url) {
  await cdp.command("Page.navigate", { url });
  await waitForSelector(cdp, ".app-layout");
}

async function stopProcess(processHandle) {
  if (processHandle.exitCode !== null) return;
  const exited = new Promise((resolvePromise) => {
    const timeout = setTimeout(resolvePromise, 5000);
    processHandle.once("exit", () => {
      clearTimeout(timeout);
      resolvePromise();
    });
  });
  if (process.platform === "win32") {
    spawnSync("taskkill.exe", ["/PID", String(processHandle.pid), "/T", "/F"], {
      stdio: "ignore",
      windowsHide: true,
    });
  } else {
    processHandle.kill();
  }
  await exited;
}

async function pressKey(cdp, key, code, windowsVirtualKeyCode) {
  const text = key === "Enter" ? String.fromCharCode(13) : undefined;
  await cdp.command("Input.dispatchKeyEvent", {
    type: key === "Enter" ? "rawKeyDown" : "keyDown",
    key,
    code,
    windowsVirtualKeyCode,
    nativeVirtualKeyCode: windowsVirtualKeyCode,
  });
  if (text) {
    await cdp.command("Input.dispatchKeyEvent", {
      type: "char",
      key,
      code,
      text,
      unmodifiedText: text,
      windowsVirtualKeyCode,
      nativeVirtualKeyCode: windowsVirtualKeyCode,
    });
  }
  await cdp.command("Input.dispatchKeyEvent", {
    type: "keyUp",
    key,
    code,
    windowsVirtualKeyCode,
    nativeVirtualKeyCode: windowsVirtualKeyCode,
  });
}

async function inspectNoSidebar(cdp, state, viewport) {
  const result = await cdp.evaluate(`(() => {
    const root = document.documentElement;
    const body = document.body;
    const layout = document.querySelector('.app-layout');
    const main = document.querySelector('main.main-content');
    const panel = document.querySelector(${JSON.stringify(states[state].formSelector)});
    const form = panel?.querySelector('form');
    const inputs = [...(form?.querySelectorAll('input') ?? [])];
    const submit = form?.querySelector('button[type="submit"]');
    const panelRect = panel?.getBoundingClientRect();
    const formRect = form?.getBoundingClientRect();
    const inputRects = inputs.map((input) => input.getBoundingClientRect());
    const submitRect = submit?.getBoundingClientRect();
    const writingModes = [panel, form, ...inputs, submit]
      .filter(Boolean)
      .map((node) => getComputedStyle(node).writingMode);
    return {
      title: document.title,
      layoutClass: layout?.className ?? '',
      mainClass: main?.className ?? '',
      panelWidth: panelRect?.width ?? 0,
      formWidth: formRect?.width ?? 0,
      inputCount: inputs.length,
      inputWidths: inputRects.map((rect) => rect.width),
      submitWidth: submitRect?.width ?? 0,
      submitTop: submitRect?.top ?? -1,
      submitBottom: submitRect?.bottom ?? -1,
      writingModes,
      scrollWidth: Math.max(root.scrollWidth, body.scrollWidth),
      viewportWidth: window.innerWidth,
      viewportHeight: window.innerHeight,
      panelVisible: Boolean(panelRect && panelRect.width > 0 && panelRect.height > 0),
      submitVisible: Boolean(submitRect && submitRect.width > 0 && submitRect.height > 0),
    };
  })()`);
  assert(
    result.title === states[state].title,
    `${state} ${viewport.width} title mismatch`,
  );
  assert(
    !result.layoutClass.includes("with-sidebar"),
    `${state} unexpectedly has sidebar`,
  );
  assert(
    result.mainClass.includes("without-sidebar"),
    `${state} main is not no-sidebar layout`,
  );
  assert(
    result.panelVisible,
    `${state} ${viewport.width} panel is not visible`,
  );
  assert(
    result.formWidth >= 280,
    `${state} ${viewport.width} form is too narrow`,
  );
  assert(
    result.inputCount === 2,
    `${state} ${viewport.width} does not have two inputs`,
  );
  assert(
    result.inputWidths.every((width) => width >= result.formWidth - 2),
    `${state} ${viewport.width} input width mismatch`,
  );
  assert(
    result.submitVisible && result.submitWidth >= 80,
    `${state} ${viewport.width} submit is not usable: ${JSON.stringify(result)}`,
  );
  assert(
    result.submitTop >= 0 && result.submitBottom <= result.viewportHeight + 1,
    `${state} ${viewport.width} submit is outside viewport: ${JSON.stringify(result)}`,
  );
  assert(
    result.scrollWidth <= result.viewportWidth,
    `${state} ${viewport.width} has horizontal overflow`,
  );
  assert(
    result.writingModes.every((mode) => !mode.startsWith("vertical")),
    `${state} ${viewport.width} has vertical writing mode`,
  );
  assert(
    result.panelWidth >= 280,
    `${state} ${viewport.width} text panel is too narrow for horizontal text`,
  );
  return result;
}

async function inspectLoginSemantics(cdp, stats) {
  const semantics = await cdp.evaluate(`(() => {
    const username = document.querySelector('input[autocomplete="username"]');
    const password = document.querySelector('input[autocomplete="current-password"]');
    const form = username?.closest('form');
    return {
      usernameType: username?.getAttribute('type'),
      usernamePlaceholder: username?.getAttribute('placeholder'),
      usernameLabel: username?.closest('label')?.textContent?.trim() ?? '',
      passwordPresent: Boolean(password),
      formPresent: Boolean(form),
    };
  })()`);
  assert(semantics.usernameType === "text", "username input type is not text");
  assert(
    semantics.usernamePlaceholder === "请输入用户名",
    "username placeholder is unstable",
  );
  assert(
    semantics.usernameLabel.includes("用户名"),
    "username input has no stable label",
  );
  assert(
    semantics.passwordPresent && semantics.formPresent,
    "login form semantics are incomplete",
  );

  await cdp.evaluate(
    `(() => document.querySelector('input[autocomplete="username"]')?.focus())()`,
  );
  await pressKey(cdp, "Tab", "Tab", 9);
  const focus = await cdp.evaluate(`(() => {
    const active = document.activeElement;
    const style = active ? getComputedStyle(active) : null;
    return {
      autocomplete: active?.getAttribute('autocomplete'),
      outlineStyle: style?.outlineStyle ?? 'none',
      outlineWidth: style?.outlineWidth ?? '0px',
    };
  })()`);
  assert(
    focus.autocomplete === "current-password",
    "Tab order does not move to password input",
  );
  assert(
    focus.outlineStyle !== "none" && focus.outlineWidth !== "0px",
    "keyboard focus is not visibly outlined",
  );

  await cdp.evaluate(`(() => {
    const username = document.querySelector('input[autocomplete="username"]');
    const password = document.querySelector('input[autocomplete="current-password"]');
    if (!username || !password) return;
    username.value = 'fixture-user';
    username.dispatchEvent(new Event('input', { bubbles: true }));
    password.value = 'fixture-password';
    password.dispatchEvent(new Event('input', { bubbles: true }));
    password.focus();
  })()`);
  const before = stats.loginSubmissions;
  await pressKey(cdp, "Enter", "Enter", 13);
  const deadline = Date.now() + 5000;
  while (Date.now() < deadline && stats.loginSubmissions === before) {
    await new Promise((resolvePromise) => setTimeout(resolvePromise, 50));
  }
  assert(
    stats.loginSubmissions > before,
    "Enter did not submit the login form",
  );
  return "ENTER";
}

async function inspectSidebar(cdp, viewport) {
  const result = await cdp.evaluate(`(() => {
    const layout = document.querySelector('.app-layout');
    const sidebar = document.querySelector('.app-sidebar');
    const main = document.querySelector('main.main-content');
    const rect = sidebar?.getBoundingClientRect();
    return {
      title: document.title,
      layoutClass: layout?.className ?? '',
      mainClass: main?.className ?? '',
      sidebarWidth: rect?.width ?? 0,
      sidebarVisible: Boolean(rect && rect.width > 0 && rect.height > 0),
      scrollWidth: Math.max(document.documentElement.scrollWidth, document.body.scrollWidth),
      viewportWidth: window.innerWidth,
    };
  })()`);
  assert(
    result.title === "医院目录 · 医院远程运维",
    `authenticated ${viewport.width} title mismatch`,
  );
  assert(
    result.layoutClass.includes("with-sidebar"),
    `authenticated ${viewport.width} sidebar layout missing`,
  );
  assert(
    !result.mainClass.includes("without-sidebar"),
    `authenticated ${viewport.width} main has no-sidebar class`,
  );
  assert(
    result.sidebarVisible,
    `authenticated ${viewport.width} sidebar is not visible`,
  );
  if (viewport.width > 760)
    assert(
      Math.abs(result.sidebarWidth - 224) <= 1,
      `authenticated ${viewport.width} sidebar width changed`,
    );
  assert(
    result.scrollWidth <= result.viewportWidth,
    `authenticated ${viewport.width} has horizontal overflow`,
  );
  return result;
}

async function main() {
  runBuild();
  const httpPort = await freePort();
  const cdpPort = await freePort();
  const stats = { loginSubmissions: 0 };
  const server = createFixtureServer(httpPort, stats);
  await new Promise((resolvePromise, rejectPromise) => {
    server.once("error", rejectPromise);
    server.listen(httpPort, "127.0.0.1", resolvePromise);
  });
  const profile = await mkdtemp(join(tmpdir(), "fe011-login-layout-"));
  const edge = spawn(
    edgePath(),
    [
      "--headless=new",
      "--disable-gpu",
      "--no-first-run",
      "--no-default-browser-check",
      "--disable-background-networking",
      `--remote-debugging-port=${cdpPort}`,
      `--user-data-dir=${profile}`,
      "about:blank",
    ],
    { stdio: "ignore", windowsHide: true },
  );
  let cdp;
  try {
    cdp = await connectToEdge(cdpPort);
    const summary = {
      signedOut: [],
      firstPassword: [],
      authenticated: [],
      loginSubmissions: 0,
      submitAssertion: "PENDING",
    };
    for (const viewport of viewports) {
      await setViewport(cdp, viewport);
      await navigate(
        cdp,
        `http://127.0.0.1:${httpPort}/?__fe011_state=signed-out`,
      );
      const result = await inspectNoSidebar(cdp, "signed-out", viewport);
      if (viewport.width === viewports[0].width) {
        summary.submitAssertion = await inspectLoginSemantics(cdp, stats);
      }
      summary.signedOut.push({
        viewport,
        formWidth: Math.round(result.formWidth),
        inputWidth: Math.round(result.inputWidths[0]),
      });
    }
    for (const viewport of viewports) {
      await setViewport(cdp, viewport);
      await navigate(
        cdp,
        `http://127.0.0.1:${httpPort}/?__fe011_state=first-password`,
      );
      const result = await inspectNoSidebar(cdp, "first-password", viewport);
      summary.firstPassword.push({
        viewport,
        formWidth: Math.round(result.formWidth),
      });
    }
    for (const viewport of [viewports[0], viewports[4]]) {
      await setViewport(cdp, viewport);
      await navigate(
        cdp,
        `http://127.0.0.1:${httpPort}/?__fe011_state=authenticated`,
      );
      const result = await inspectSidebar(cdp, viewport);
      summary.authenticated.push({
        viewport,
        sidebarWidth: Math.round(result.sidebarWidth),
      });
    }
    summary.loginSubmissions = stats.loginSubmissions;
    assert(
      summary.loginSubmissions >= 1,
      "no browser login submission was observed",
    );
    console.log("RESULT: PASS");
    console.log(
      `VIEWPORTS: ${viewports.map(({ width, height }) => `${width}x${height}`).join(", ")}`,
    );
    console.log(`SIGNED_OUT_CASES: ${summary.signedOut.length}`);
    console.log(`FIRST_PASSWORD_CASES: ${summary.firstPassword.length}`);
    console.log(`AUTHENTICATED_CASES: ${summary.authenticated.length}`);
    console.log(`LOGIN_SUBMISSIONS: ${summary.loginSubmissions}`);
    console.log(`SUBMIT_ASSERTION: ${summary.submitAssertion}`);
    console.log(`DETAILS: ${JSON.stringify(summary)}`);
  } finally {
    if (cdp) {
      try {
        await cdp.command("Browser.close");
      } catch {
        // Browser.close closes the DevTools target before its response is observable.
      }
    }
    cdp?.close();
    await stopProcess(edge);
    await new Promise((resolvePromise) => server.close(resolvePromise));
    for (let attempt = 0; attempt < 5; attempt += 1) {
      try {
        await rm(profile, {
          recursive: true,
          force: true,
          maxRetries: 20,
          retryDelay: 250,
        });
        break;
      } catch (error) {
        if (attempt === 4) throw error;
        await new Promise((resolvePromise) => setTimeout(resolvePromise, 100));
      }
    }
  }
}

main().catch((error) => {
  console.error(`RESULT: FAIL\nREASON: ${error.message}`);
  process.exitCode = 1;
});
