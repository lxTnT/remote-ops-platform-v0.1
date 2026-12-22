(function () {
    'use strict';

    const contextKey = 'remote-ops-desktop-context';
    const uuid = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i;
    const utcTimestamp = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z$/;
    const minute = 60_000;
    const expiryRefresh = 30_000;

    function readContext() {
        try {
            const context = JSON.parse(window.sessionStorage.getItem(contextKey));
            if (context && typeof context.leaseId === 'string' && uuid.test(context.leaseId)
                    && typeof context.openedByPlatform === 'boolean'
                    && (context.collaborationId === undefined
                        || (typeof context.collaborationId === 'string' && uuid.test(context.collaborationId)))) {
                return context;
            }
        } catch (error) {
            // A direct Guacamole page has no RemoteOps launch context.
        }
        return null;
    }

    const context = readContext();
    if (!context) return;

    const failedStates = new Set(['DISCONNECTED', 'TUNNEL_ERROR', 'CLIENT_ERROR']);
    const terminalStates = new Set([
        'expired', 'released', 'force_released', 'collaboration_ended',
        'collaboration_ended_reconnectable'
    ]);
    const statusCopy = new Map([
        ['checking', ['远程桌面已断开', '正在确认会话状态。']],
        ['ending', ['远程会话正在结束', '平台正在确认连接关闭。']],
        ['active', ['远程桌面连接中断', '请返回「我的会话」检查当前连接并重试。']],
        ['unknown', ['暂时无法确认会话状态', '请检查网络，或返回「我的会话」查看连接状态。']],
        ['expired', ['租约已到期', '工作空间已释放，可返回平台重新申请。']],
        ['released', ['租约已释放', '可返回平台查看会话记录。']],
        ['force_released', ['管理员已回收工作空间', '可返回平台查看会话记录。']],
        ['collaboration_ended', ['协作已结束', '本次临时访问权限已收回。如需再次加入，请联系发起人重新邀请。']],
        ['collaboration_ended_reconnectable', ['协作已结束', '租约已保留，可在「我的会话」重新连接。']],
        ['reconnectable', ['远程桌面已断开', '租约仍然保留，可在「我的会话」重新连接。']],
        ['signed_out', ['平台登录状态已失效', '请返回 RemoteOps 重新登录。']],
        ['inaccessible', ['远程会话入口已不可用', '请返回 RemoteOps 查看当前会话。']]
    ]);

    // Guacamole 1.6.0 loads extensions before Angular bootstraps. Preserve its
    // connection and parameter prompts, but do not mount its logout/reconnect
    // notification (including its automatic reconnect timer) after a failure.
    angular.module('client').config(['$provide', function ($provide) {
        $provide.decorator('guacClientNotificationDirective', ['$delegate', function ($delegate) {
            const directive = $delegate[0];
            delete directive.templateUrl;
            directive.template = `
                <div class="client-status-modal"
                     ng-class="{ shown: status && !remoteOpsConnectionFailed(client.clientState.connectionState) }">
                    <guac-modal>
                        <guac-notification ng-if="!remoteOpsConnectionFailed(client.clientState.connectionState)"
                                           notification="status"></guac-notification>
                    </guac-modal>
                </div>`;
            const original = directive.controller;
            directive.controller = [...original.slice(0, -1), function ($scope, $injector, $element) {
                $scope.remoteOpsConnectionFailed = function (state) {
                    return failedStates.has(state);
                };
                original[original.length - 1].call(this, $scope, $injector, $element);
            }];
            return $delegate;
        }]);
    }]);

    angular.module('index').run(['$rootScope', 'guacClientManager', function ($rootScope, manager) {
        const endpoint = `/api/v1/leases/${context.leaseId}/desktop-exit`
            + (context.collaborationId ? `?collaboration_id=${context.collaborationId}` : '');
        const expiryEndpoint = endpoint + (context.collaborationId ? '&' : '?') + 'include_expiry=true';
        const sessionsPath = context.collaborationId ? '/sessions' : `/sessions?lease_id=${context.leaseId}`;
        const dialog = document.createElement('dialog');
        const title = document.createElement('h1');
        const detail = document.createElement('p');
        const link = document.createElement('a');
        let failed = false;
        let stopped = false;
        let retryTimer;
        let awaitingRelease = false;
        let probe;
        let attempts = 0;
        let connected = false;
        let expirySupported = true;
        let expiryTimer;
        let expiryProbe;
        let expiryNotice;
        let announcedExpiry;
        let announcedThreshold = 0;

        dialog.className = 'remote-ops-desktop-exit';
        dialog.setAttribute('aria-labelledby', 'remote-ops-exit-title');
        dialog.setAttribute('aria-describedby', 'remote-ops-exit-detail');
        detail.setAttribute('aria-live', 'polite');
        title.id = 'remote-ops-exit-title';
        detail.id = 'remote-ops-exit-detail';
        link.href = sessionsPath;
        link.textContent = '返回我的会话';
        dialog.append(title, detail, link);
        dialog.addEventListener('cancel', (event) => event.preventDefault());
        // The Guacamole document keyboard listener should not handle keys from
        // the return link while the terminal/recovery dialog owns focus.
        for (const type of ['keydown', 'keypress', 'keyup']) {
            dialog.addEventListener(type, (event) => event.stopPropagation());
        }
        link.addEventListener('click', (event) => {
            if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
            event.preventDefault();
            window.sessionStorage.removeItem(contextKey);
            window.location.replace(sessionsPath);
        });

        function removeExpiryNotice() {
            if (expiryNotice) expiryNotice.remove();
            expiryNotice = null;
        }

        function showExpiryNotice(minutes, canRenew) {
            removeExpiryNotice();
            const notice = document.createElement('aside');
            const message = document.createElement('p');
            const dismiss = document.createElement('button');
            notice.className = 'remote-ops-desktop-expiry';
            notice.setAttribute('aria-label', '租约到期提醒');
            message.setAttribute('role', 'status');
            dismiss.type = 'button';
            dismiss.textContent = '关闭提醒';
            dismiss.addEventListener('click', removeExpiryNotice);
            notice.append(message);
            if (canRenew && !context.collaborationId) {
                const renew = document.createElement('a');
                renew.href = sessionsPath;
                renew.target = '_blank';
                renew.rel = 'noopener';
                renew.textContent = '前往平台续用';
                notice.append(renew);
            }
            notice.append(dismiss);
            for (const type of ['keydown', 'keypress', 'keyup']) {
                notice.addEventListener(type, (event) => event.stopPropagation());
            }
            document.body.append(notice);
            message.textContent = `租约将在 ${minutes} 分钟内到期。`;
            expiryNotice = notice;
        }

        function pauseExpiry() {
            window.clearTimeout(expiryTimer);
            if (expiryProbe) expiryProbe.abort();
            expiryProbe = null;
            removeExpiryNotice();
        }

        async function fetchStatus(path, controller) {
            const timeout = window.setTimeout(() => controller.abort(), 5000);
            try {
                const response = await window.fetch(path, {
                    credentials: 'same-origin',
                    cache: 'no-store',
                    signal: controller.signal
                });
                if (response.status === 401) return { state: 'signed_out' };
                if (response.status === 403 || response.status === 404) return { state: 'inaccessible' };
                if (response.ok) {
                    const body = await response.json();
                    if (body && (terminalStates.has(body.state) || body.state === 'active'
                            || body.state === 'ending' || body.state === 'reconnectable')) {
                        return body;
                    }
                }
            } catch (error) {
                // A timeout, network failure or unknown response is recoverable.
            } finally {
                window.clearTimeout(timeout);
            }
            return { state: 'unknown' };
        }

        async function readExpiry() {
            if (!connected || failed || stopped || document.hidden || !expirySupported || expiryProbe
                    || window.navigator?.onLine === false) return;
            window.clearTimeout(expiryTimer);
            const controller = new AbortController();
            expiryProbe = controller;
            const startedAt = window.performance.now();
            const body = await fetchStatus(expiryEndpoint, controller);
            if (expiryProbe !== controller) return;
            expiryProbe = null;
            if (document.hidden) return;

            if (body.state !== 'active' || controller.signal.aborted) {
                removeExpiryNotice();
                if (body.state === 'unknown' || body.state === 'ending' || controller.signal.aborted) {
                    expiryTimer = window.setTimeout(readExpiry, expiryRefresh);
                } else {
                    expirySupported = false;
                }
                return;
            }

            const expiry = body.lease_expiry;
            const observed = expiry && utcTimestamp.test(expiry.server_time) ? Date.parse(expiry.server_time) : NaN;
            const deadline = expiry && utcTimestamp.test(expiry.expected_end_at) ? Date.parse(expiry.expected_end_at) : NaN;
            // Bound the sample's age by the round trip so a response arriving
            // after the deadline cannot announce an overdue lease as upcoming.
            const remaining = deadline - observed - (window.performance.now() - startedAt);
            if (!expiry || !(remaining > 0) || typeof expiry.can_renew !== 'boolean') {
                removeExpiryNotice();
                // Older servers and desktops without an eligible deadline
                // still support the original exit check, with no expiry polling.
                expirySupported = false;
                return;
            }

            if (deadline !== announcedExpiry) {
                removeExpiryNotice();
                announcedExpiry = deadline;
                announcedThreshold = 0;
            }
            const threshold = remaining <= 2 * minute ? 2 : remaining <= 10 * minute ? 1 : 0;
            if (threshold > announcedThreshold) {
                announcedThreshold = threshold;
                showExpiryNotice(threshold === 2 ? 2 : 10, expiry.can_renew);
            }

            // Read again at a threshold or at the normal refresh interval.
            // The server's clock, rather than the browser's wall clock, controls
            // the displayed warning. Re-read when the tab becomes visible.
            const nextThreshold = threshold === 0 ? 10 * minute : threshold === 1 ? 2 * minute : 0;
            const delay = Math.min(expiryRefresh, remaining - nextThreshold);
            expiryTimer = window.setTimeout(() => {
                if (delay === remaining) removeExpiryNotice();
                void readExpiry();
            }, Math.max(1, delay));
        }

        function show(state) {
            const [heading, description] = statusCopy.get(state);
            dialog.dataset.remoteOpsDesktopState = state;
            title.textContent = heading;
            detail.textContent = description;
            if (!dialog.isConnected) document.body.append(dialog);
            if (!dialog.open) {
                document.body.classList.add('remote-ops-desktop-exit-visible');
                dialog.showModal();
            }
        }

        function restore() {
            if (!failed || stopped) return;
            failed = false;
            awaitingRelease = false;
            window.clearTimeout(retryTimer);
            if (probe) probe.abort();
            probe = null;
            if (dialog.open) dialog.close();
            document.body.classList.remove('remote-ops-desktop-exit-visible');
        }

        async function readState() {
            if (!failed || stopped || probe) return;
            window.clearTimeout(retryTimer);
            const controller = new AbortController();
            probe = controller;
            const { state } = await fetchStatus(endpoint, controller);

            if (probe !== controller) return;
            probe = null;
            show(state);
            if (state !== 'unknown') awaitingRelease = state === 'ending';
            if (terminalStates.has(state)) {
                stopped = true;
                if (context.openedByPlatform) window.close();
            } else if (state !== 'signed_out' && state !== 'inaccessible') {
                attempts += 1;
                const fastLimit = context.collaborationId ? 70 : 30;
                if (attempts < fastLimit || awaitingRelease) {
                    retryTimer = window.setTimeout(readState, attempts < fastLimit ? 2000 : 30000);
                }
            }
        }

        function onFailure() {
            connected = false;
            pauseExpiry();
            if (failed || stopped) return;
            failed = true;
            attempts = 0;
            show('checking');
            void readState();
        }

        $rootScope.$watch(() => {
            const states = Object.values(manager.getManagedClients()).map((client) => client.clientState.connectionState);
            if (states.includes('CONNECTED')) return 'connected';
            if (states.some((state) => failedStates.has(state))) return 'failed';
            return 'pending';
        }, (state) => {
            if (state === 'failed') onFailure();
            else if (state === 'connected') {
                restore();
                if (!connected && !stopped) {
                    connected = true;
                    expirySupported = true;
                    void readExpiry();
                }
            } else if (connected) {
                connected = false;
                pauseExpiry();
            }
        });

        for (const event of [
            'guacLoginFailed', 'guacInvalidCredentials', 'guacInsufficientCredentials',
            'guacFatalPageError', 'guacLogout'
        ]) {
            $rootScope.$on(event, onFailure);
        }
        window.addEventListener('online', () => {
            window.clearTimeout(retryTimer);
            void readState();
            void readExpiry();
        });
        window.addEventListener('offline', pauseExpiry);
        window.addEventListener('pagehide', pauseExpiry);
        window.addEventListener('pageshow', () => { void readExpiry(); });
        document.addEventListener('visibilitychange', () => {
            if (document.hidden) pauseExpiry();
            else if (failed && awaitingRelease) void readState();
            else void readExpiry();
        });
    }]);
})();
