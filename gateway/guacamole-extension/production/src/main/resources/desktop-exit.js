(function () {
    'use strict';

    const contextKey = 'remote-ops-desktop-context';
    const uuid = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i;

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
        ['collaboration_ended', ['协作已结束', '当前协作桌面已断开。']],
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
        const sessionsPath = context.collaborationId ? '/sessions' : `/sessions?lease_id=${context.leaseId}`;
        const dialog = document.createElement('dialog');
        const title = document.createElement('h1');
        const detail = document.createElement('p');
        const link = document.createElement('a');
        let failed = false;
        let stopped = false;
        let retryTimer;
        let probe;
        let attempts = 0;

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
            window.clearTimeout(retryTimer);
            if (probe) probe.abort();
            probe = null;
            if (dialog.open) dialog.close();
            document.body.classList.remove('remote-ops-desktop-exit-visible');
        }

        async function readState() {
            if (!failed || stopped || probe) return;
            const controller = new AbortController();
            probe = controller;
            const timeout = window.setTimeout(() => controller.abort(), 5000);
            let state = 'unknown';
            try {
                const response = await window.fetch(endpoint, {
                    credentials: 'same-origin',
                    cache: 'no-store',
                    signal: controller.signal
                });
                if (response.status === 401) state = 'signed_out';
                else if (response.status === 403 || response.status === 404) state = 'inaccessible';
                else if (response.ok) {
                    const body = await response.json();
                    if (body && (terminalStates.has(body.state) || body.state === 'active'
                            || body.state === 'ending' || body.state === 'reconnectable')) {
                        state = body.state;
                    }
                }
            } catch (error) {
                // A timeout, network failure or unknown response is recoverable.
            } finally {
                window.clearTimeout(timeout);
            }

            if (probe !== controller) return;
            probe = null;
            show(state);
            if (terminalStates.has(state)) {
                stopped = true;
                if (context.openedByPlatform) window.close();
            } else if (state !== 'signed_out' && state !== 'inaccessible' && ++attempts < 30) {
                // The socket may close before the backend records the final
                // release. Read again for a bounded period after the failure.
                retryTimer = window.setTimeout(readState, 2000);
            }
        }

        function onFailure() {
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
            else if (state === 'connected') restore();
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
        });
    }]);
})();
