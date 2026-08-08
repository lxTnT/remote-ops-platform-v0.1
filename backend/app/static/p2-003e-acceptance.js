(() => {
  const $ = (id) => document.getElementById(id);
  const message = $("message");
  const sameOriginHeaders = {
    "Content-Type": "application/json",
    Origin: window.location.origin,
  };

  const safeError = async (response) => {
    try {
      const body = await response.json();
      return body?.error?.code || "REQUEST_REJECTED";
    } catch (_) {
      return "REQUEST_REJECTED";
    }
  };

  const show = (id) => $(id).classList.remove("hidden");
  const hide = (id) => $(id).classList.add("hidden");

  async function sessionState() {
    const response = await fetch("/api/v1/auth/me", {
      credentials: "same-origin",
      cache: "no-store",
    });
    if (!response.ok) {
      show("login");
      hide("change");
      hide("workspace");
      return;
    }
    const body = await response.json();
    hide("login");
    if (body.password_change_required) {
      show("change");
      hide("workspace");
      message.textContent = "首次登录必须先修改密码。";
      return;
    }
    hide("change");
    show("workspace");
  }

  $("login-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    message.textContent = "正在安全登录…";
    const response = await fetch("/api/v1/auth/local/login", {
      method: "POST",
      credentials: "same-origin",
      cache: "no-store",
      headers: sameOriginHeaders,
      body: JSON.stringify({ username: $("username").value, password: $("password").value }),
    });
    $("password").value = "";
    if (!response.ok) {
      message.textContent = `登录被拒绝：${await safeError(response)}`;
      return;
    }
    await sessionState();
  });

  $("change-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    message.textContent = "正在修改密码…";
    const response = await fetch("/api/v1/auth/local/change-password", {
      method: "POST",
      credentials: "same-origin",
      cache: "no-store",
      headers: sameOriginHeaders,
      body: JSON.stringify({
        current_password: $("current-password").value,
        new_password: $("new-password").value,
      }),
    });
    $("current-password").value = "";
    $("new-password").value = "";
    if (!response.ok) {
      message.textContent = `密码修改被拒绝：${await safeError(response)}`;
      return;
    }
    await sessionState();
  });

  $("start").addEventListener("click", async () => {
    $("start").disabled = true;
    message.textContent = "正在创建受控会话…";
    const launch = await fetch("/api/v1/p2-003e/acceptance/launch", {
      method: "POST",
      credentials: "same-origin",
      cache: "no-store",
      headers: sameOriginHeaders,
      body: "{}",
    });
    if (!launch.ok) {
      message.textContent = `受控会话被拒绝：${await safeError(launch)}`;
      $("start").disabled = false;
      return;
    }
    const launchBody = await launch.json();
    // The lease UUID is not a credential. Keeping it in same-origin session
    // storage gives the company operator an exact identifier for the required
    // release/force-release closure without putting it in a URL or log.
    sessionStorage.setItem("remote_ops_p2_003e_lease_id", launchBody.lease_id);
    const redeem = await fetch("/v1/browser/redeem", {
      method: "POST",
      credentials: "same-origin",
      cache: "no-store",
      redirect: "manual",
      headers: sameOriginHeaders,
      body: JSON.stringify({
        launch_reference: launchBody.launch_reference,
        redeem_attempt_id: crypto.randomUUID(),
      }),
    });
    if (redeem.type !== "opaqueredirect" && redeem.status !== 303) {
      message.textContent = `浏览器兑换被拒绝：${await safeError(redeem)}`;
      $("start").disabled = false;
      return;
    }
    message.textContent = "正在进入受控 Guacamole 会话…";
    window.location.assign("/v1/browser/handoff");
  });

  sessionState();
})();
