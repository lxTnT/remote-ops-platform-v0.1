# ruff: noqa: E501
"""Controlled same-origin browser acceptance page for P2-003E.

This is a company-only acceptance aid, enabled explicitly and never presented
as the product UI.  It uses local-account credentials only in a same-origin
POST to the API, relies on Secure HttpOnly session cookies, and never places a
password, bearer token, target address, or Gateway ticket in a URL or log.
Gateway carries its short-lived ticket solely in HttpOnly cookies.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends
from fastapi.responses import HTMLResponse

from app.api.errors import AppError
from app.core.config import Settings, get_settings

router = APIRouter(tags=["p2-003e-acceptance"])


_PAGE = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="referrer" content="no-referrer">
<meta http-equiv="Cache-Control" content="no-store"><title>P2-003E 受控验收</title>
<style>body{font-family:system-ui,sans-serif;max-width:48rem;margin:3rem auto;padding:0 1rem}button,input,select{font:inherit;padding:.5rem;margin:.2rem 0}label{display:block}#message{min-height:2rem}.hidden{display:none}</style>
</head><body><h1>P2-003E 受控浏览器验收</h1>
<p>仅用于已审批的脱敏测试环境。此页面不会显示医院地址、Bearer 或一次性票据；本地密码仅以同源 HTTPS POST 提交，不会写入 URL。</p>
<section id="login"><h2>本地账号登录</h2><form id="login-form"><label>用户名 <input id="username" autocomplete="username" required></label><label>密码 <input id="password" type="password" autocomplete="current-password" required></label><button type="submit">安全登录</button></form></section>
<section id="change" class="hidden"><h2>首次改密</h2><form id="change-form"><label>当前密码 <input id="current-password" type="password" autocomplete="current-password" required></label><label>新密码 <input id="new-password" type="password" autocomplete="new-password" required></label><button type="submit">修改并继续</button></form></section>
<section id="workspace" class="hidden"><label>已启用远程环境 <select id="environment"></select></label><button id="start" type="button">创建受控会话并进入 Guacamole</button></section><p id="message" role="status"></p>
<script>
(() => {
 const $ = id => document.getElementById(id); const message = $('message');
 const safeError = async response => { try { const body = await response.json(); return body?.error?.code || 'REQUEST_REJECTED'; } catch (_) { return 'REQUEST_REJECTED'; } };
 const sameOriginHeaders = {'Content-Type':'application/json', 'Origin':window.location.origin};
 function show(id) { $(id).classList.remove('hidden'); } function hide(id) { $(id).classList.add('hidden'); }
 async function load() {
   const response = await fetch('/api/v1/remote-environments?status=ENABLED&limit=100', {credentials:'same-origin', cache:'no-store'});
   if (!response.ok) { message.textContent = '无法读取受控环境：' + await safeError(response); return; }
   const values = await response.json();
   const select = $('environment');
   for (const item of values) { const option = document.createElement('option'); option.value = item.id; option.textContent = item.name + ' (' + item.environment_type + ')'; select.appendChild(option); }
   if (!values.length) message.textContent = '没有可用的已启用远程环境。请按受控 Fixture 手册创建后重试。';
 }
 async function sessionState() {
   const response = await fetch('/api/v1/auth/me', {credentials:'same-origin', cache:'no-store'});
   if (!response.ok) { show('login'); hide('change'); hide('workspace'); return; }
   const body = await response.json(); hide('login');
   if (body.password_change_required) { show('change'); hide('workspace'); message.textContent = '首次登录必须先修改密码。'; return; }
   hide('change'); show('workspace'); await load();
 }
 $('login-form').addEventListener('submit', async event => {
   event.preventDefault(); message.textContent = '正在安全登录…';
   const response = await fetch('/api/v1/auth/local/login', {method:'POST', credentials:'same-origin', cache:'no-store', headers:sameOriginHeaders, body:JSON.stringify({username:$('username').value, password:$('password').value})});
   $('password').value = '';
   if (!response.ok) { message.textContent = '登录被拒绝：' + await safeError(response); return; }
   await sessionState();
 });
 $('change-form').addEventListener('submit', async event => {
   event.preventDefault(); message.textContent = '正在修改密码…';
   const response = await fetch('/api/v1/auth/local/change-password', {method:'POST', credentials:'same-origin', cache:'no-store', headers:sameOriginHeaders, body:JSON.stringify({current_password:$('current-password').value, new_password:$('new-password').value})});
   $('current-password').value = ''; $('new-password').value = '';
   if (!response.ok) { message.textContent = '密码修改被拒绝：' + await safeError(response); return; }
   await sessionState();
 });
 $('start').addEventListener('click', async () => {
   const environmentId = $('environment').value; if (!environmentId) return;
   $('start').disabled = true; message.textContent = '正在创建受控会话…';
   const requestId = crypto.randomUUID();
   const lease = await fetch('/api/v1/remote-environments/' + encodeURIComponent(environmentId) + '/leases', {method:'POST', credentials:'same-origin', cache:'no-store', headers:sameOriginHeaders, body:JSON.stringify({duration_minutes:60, reason:'P2-003E controlled browser acceptance', idempotency_key:'p2-003e-lease:' + requestId})});
   if (!lease.ok) { message.textContent = '租约被拒绝：' + await safeError(lease); $('start').disabled=false; return; }
   const leaseBody = await lease.json();
   const launch = await fetch('/api/v1/leases/' + encodeURIComponent(leaseBody.id) + '/launch', {method:'POST', credentials:'same-origin', cache:'no-store', headers:sameOriginHeaders, body:JSON.stringify({idempotency_key:'p2-003e-launch:' + requestId})});
   if (!launch.ok) { message.textContent = '启动被拒绝：' + await safeError(launch); $('start').disabled=false; return; }
   const launchBody = await launch.json();
   const redeem = await fetch('/v1/browser/redeem', {method:'POST', credentials:'same-origin', cache:'no-store', redirect:'manual', headers:sameOriginHeaders, body:JSON.stringify({launch_reference:launchBody.launch_reference, redeem_attempt_id:crypto.randomUUID()})});
   if (redeem.type !== 'opaqueredirect' && redeem.status !== 303) { message.textContent = '浏览器兑换被拒绝：' + await safeError(redeem); $('start').disabled=false; return; }
   message.textContent = '正在进入受控 Guacamole 会话…'; window.location.assign('/v1/browser/handoff');
 });
 sessionState();
})();
</script></body></html>"""


@router.get("/p2-003e/acceptance", response_class=HTMLResponse)
def acceptance_page(
    settings: Annotated[Settings, Depends(get_settings)],
) -> HTMLResponse:
    if not settings.p2_003e_acceptance_ui_enabled:
        raise AppError("RESOURCE_NOT_FOUND", "Resource not found", 404)
    return HTMLResponse(
        _PAGE,
        headers={
            "Cache-Control": "no-store",
            "Pragma": "no-cache",
            "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'self'; connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
        },
    )


__all__ = ["router"]
