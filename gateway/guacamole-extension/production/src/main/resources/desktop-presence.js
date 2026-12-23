;(function () {
    'use strict';
    let context;
    const uuid = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i;
    try {
        context = JSON.parse(window.sessionStorage.getItem('remote-ops-desktop-context'));
        if (!context || !uuid.test(context.leaseId)
                || (context.collaborationId !== undefined && !uuid.test(context.collaborationId))) return;
    } catch {
        return;
    }
    const guest = Boolean(context.collaborationId);
    const url = `/api/v1/leases/${context.leaseId}/collaboration/presence`
        + (guest ? `?collaboration_id=${context.collaborationId}` : '');
    angular.module('index').run(['$rootScope', 'guacClientManager', function (root, manager) {
        const badge = document.createElement('div');
        badge.className = 'remote-ops-desktop-presence';
        let mode = 'idle';
        let poll;
        let clock;
        let request;
        let seen = false;
        let departed = false;

        function reset() {
            if (request) request.abort();
            request = null;
            window.clearTimeout(poll);
            window.clearInterval(clock);
            badge.remove();
        }

        function show(message) {
            const dialog = document.querySelector('.remote-ops-desktop-exit[open]');
            if (mode === 'lost' && (!dialog || dialog.dataset.remoteOpsDesktopState !== 'active')) {
                badge.remove();
                return;
            }
            const parent = mode === 'lost' ? dialog : document.body;
            if (badge.parentElement !== parent) parent.append(badge);
            badge.textContent = message;
        }

        async function check() {
            window.clearTimeout(poll);
            if (document.hidden || mode === 'idle' || departed) return reset();
            if (request) return;
            const controller = new AbortController();
            request = controller;
            const timeout = window.setTimeout(() => controller.abort(), 4000);
            const started = performance.now();
            let next = 5000;
            try {
                const response = await window.fetch(url, {
                    credentials: 'same-origin', cache: 'no-store', signal: controller.signal
                });
                if (request !== controller) return;
                if ([401, 403, 404].includes(response.status)) return reset();
                if (!response.ok) throw new Error();
                const result = await response.json();
                if (request !== controller) return;
                window.clearInterval(clock);
                const peer = typeof result.peer === 'string' ? result.peer : '';
                if (result.state === 'none') {
                    badge.remove();
                    next = guest ? 0 : 12000;
                    seen = false;
                } else if (result.state === 'away') {
                    seen = true;
                    const draw = () => {
                        const elapsed = performance.now() - started;
                        const seconds = Math.ceil((result.owner_remaining_ms - elapsed) / 1000);
                        show(elapsed < 8000 && seconds > 0 && seconds <= 120
                            ? `发起人断线 · 等待恢复约 ${seconds} 秒`
                            : '正在核对发起人连接');
                    };
                    draw();
                    clock = window.setInterval(draw, 1000);
                } else if (result.state === 'both' && peer) {
                    seen = true;
                    show(`2 人协作 · ${peer} 与我`);
                } else if (result.state === 'owner' && peer) {
                    seen = true;
                    show(guest ? '发起人在线，请返回平台重新加入' : `1 人在线 · ${peer} 尚未连接`);
                } else if (result.state === 'left') {
                    departed = true;
                    show('协作者已退出 · 临时权限已收回');
                    next = 0;
                    poll = window.setTimeout(reset, 6000);
                } else if (result.state === 'ending') {
                    show('协作正在结束');
                } else if (seen) show('协作状态待确认');
            } catch {
                if (request === controller) {
                    window.clearInterval(clock);
                    if (seen) show('协作状态待确认');
                    else badge.remove();
                }
            } finally {
                window.clearTimeout(timeout);
                if (request === controller) {
                    request = null;
                    if (next) poll = window.setTimeout(check, next);
                }
            }
        }

        root.$watch(() => {
            const states = Object.values(manager.getManagedClients()).map(item => item.clientState.connectionState);
            if (states.includes('CONNECTED')) return 'connected';
            if (guest && states.some(state => ['DISCONNECTED', 'TUNNEL_ERROR', 'CLIENT_ERROR'].includes(state))) return 'lost';
            return 'idle';
        }, state => {
            reset();
            mode = state;
            void check();
        });
        document.addEventListener('visibilitychange', check);
        window.addEventListener('pagehide', reset);
        window.addEventListener('pageshow', check);
    }]);
})();
