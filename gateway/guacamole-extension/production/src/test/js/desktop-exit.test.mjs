import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { setImmediate } from 'node:timers/promises';
import { test } from 'node:test';
import { runInNewContext } from 'node:vm';

const script = readFileSync(new URL('../../main/resources/desktop-exit.js', import.meta.url), 'utf8');
const leaseId = '2cf8c141-1c35-405e-82e9-367f9970a651';
const collaborationId = '277ce20d-9a06-4949-8feb-860dfd1f0fb7';
const storageKey = 'remote-ops-desktop-context';

function element() {
    return {
        children: [],
        events: new Map(),
        dataset: {},
        classList: new Set(),
        addEventListener(type, listener) { this.events.set(type, listener); },
        setAttribute() {},
        append(...children) {
            children.forEach((child) => {
                child.isConnected = true;
                child.parentElement = this;
            });
            this.children.push(...children);
        },
        remove() {
            this.parentElement.children = this.parentElement.children.filter((child) => child !== this);
            this.parentElement = null;
            this.isConnected = false;
        },
        showModal() { this.open = true; },
        close() { this.open = false; }
    };
}

function launch(context, replies = []) {
    const storage = new Map(context ? [[storageKey, JSON.stringify(context)]] : []);
    const requests = [];
    const timers = new Map();
    const handlers = new Map();
    const windowEvents = new Map();
    const documentEvents = new Map();
    const body = element();
    body.classList.remove = body.classList.delete.bind(body.classList);
    const document = {
        body,
        hidden: false,
        createElement: element,
        addEventListener: (name, handler) => documentEvents.set(name, handler)
    };
    const directive = { templateUrl: 'original.html', controller: ['$scope', '$injector', '$element', () => {}] };
    const moduleCalls = [];
    let timerId = 0;
    let closeCalls = 0;
    let location;
    let clientState = 'IDLE';
    let elapsed = 0;
    let watch;
    const root = {
        $on: (event, handler) => handlers.set(event, handler),
        $watch: (read, listener) => { watch = () => listener(read()); }
    };
    const manager = { getManagedClients: () => ({ example: { clientState: { connectionState: clientState } } }) };
    const provider = {
        decorator(name, definition) {
            assert.equal(name, 'guacClientNotificationDirective');
            definition.at(-1)([directive]);
        }
    };
    const angular = {
        module(name) {
            moduleCalls.push(name);
            return {
                config: (definition) => definition.at(-1)(provider),
                run: (definition) => definition.at(-1)(root, manager)
            };
        }
    };
    const browser = {
        sessionStorage: { getItem: (key) => storage.get(key), removeItem: (key) => storage.delete(key) },
        location: { replace: (path) => { location = path; } },
        performance: { now: () => elapsed },
        close: () => { closeCalls += 1; },
        addEventListener: (name, handler) => windowEvents.set(name, handler),
        setTimeout: (callback, delay) => { timers.set(++timerId, { callback, delay }); return timerId; },
        clearTimeout: (id) => { timers.delete(id); },
        async fetch(path, options) {
            requests.push({ path, options });
            const result = replies.shift();
            if (result instanceof Error) throw result;
            if (typeof result === 'function') return result();
            if (typeof result === 'number') return { status: result, ok: false };
            return { status: 200, ok: true, json: async () => typeof result === 'object' ? result : { state: result } };
        }
    };

    runInNewContext(script, { window: browser, document, angular, AbortController });
    return {
        body, directive, requests, moduleCalls, handlers, storage,
        get closeCalls() { return closeCalls; },
        get location() { return location; },
        get dialog() { return body.children.find((node) => node.className === 'remote-ops-desktop-exit'); },
        get warning() { return body.children.find((node) => node.className === 'remote-ops-desktop-expiry'); },
        get timerCount() { return timers.size; },
        state(next) { clientState = next; watch(); },
        elapse(ms) { elapsed += ms; },
        online() { windowEvents.get('online')(); },
        visibility(hidden) {
            document.hidden = hidden;
            documentEvents.get('visibilitychange')();
        },
        async nextRead(delay = 2000) {
            const retry = [...timers].find(([, timer]) => timer.delay === delay);
            assert.ok(retry, 'status retry was scheduled');
            timers.delete(retry[0]);
            retry[1].callback();
            await setImmediate();
        }
    };
}

test('direct and malformed contexts leave Guacamole untouched', () => {
    assert.deepEqual(launch(null).moduleCalls, []);
    assert.deepEqual(launch({ leaseId: '../other', openedByPlatform: true }).moduleCalls, []);
    assert.deepEqual(launch({ leaseId, collaborationId: 'invalid', openedByPlatform: true }).moduleCalls, []);
});

test('healthy desktop preserves native prompts and legacy servers do not start expiry polling', async () => {
    const view = launch({ leaseId, openedByPlatform: true }, ['active']);
    view.state('WAITING');
    assert.equal(view.requests.length, 0);
    view.state('CONNECTED');
    await setImmediate();
    assert.equal(view.requests.length, 1);
    assert.equal(view.timerCount, 0);
    assert.equal(view.warning, undefined);
    assert.equal(view.dialog, undefined);
    assert.ok(view.directive.template.includes('ng-if="!remoteOpsConnectionFailed'));
    const scope = {};
    view.directive.controller.at(-1)(scope);
    assert.equal(scope.remoteOpsConnectionFailed('WAITING'), false);
    for (const state of ['TUNNEL_ERROR', 'DISCONNECTED', 'CLIENT_ERROR']) {
        assert.equal(scope.remoteOpsConnectionFailed(state), true);
    }
});

test('closing tunnel waits for confirmed expiry and keeps fallback if close is refused', async () => {
    const view = launch({ leaseId, openedByPlatform: true }, ['ending', 'expired']);
    view.state('DISCONNECTED');
    assert.equal(view.dialog.dataset.remoteOpsDesktopState, 'checking');
    await setImmediate();
    assert.equal(view.dialog.dataset.remoteOpsDesktopState, 'ending');
    assert.equal(view.closeCalls, 0);
    assert.equal(view.requests[0].path, `/api/v1/leases/${leaseId}/desktop-exit`);
    assert.equal(view.requests[0].options.credentials, 'same-origin');
    await view.nextRead();
    assert.equal(view.dialog.dataset.remoteOpsDesktopState, 'expired');
    assert.equal(view.closeCalls, 1);
    assert.equal(view.dialog.open, true);
    const link = view.dialog.children[2];
    assert.equal(link.href, `/sessions?lease_id=${leaseId}`);
    link.events.get('click')({ button: 0, preventDefault() {} });
    assert.equal(view.location, link.href);
    assert.equal(view.storage.has(storageKey), false);
});

test('guest authentication fallback is scoped to the collaboration and preserves same tab', async () => {
    for (const authFailure of ['guacLoginFailed', 'guacInvalidCredentials', 'guacInsufficientCredentials']) {
        const view = launch({ leaseId, collaborationId, openedByPlatform: false }, ['collaboration_ended']);
        view.handlers.get(authFailure)();
        await setImmediate();
        assert.equal(view.dialog.dataset.remoteOpsDesktopState, 'collaboration_ended');
        assert.equal(view.requests[0].path, `/api/v1/leases/${leaseId}/desktop-exit?collaboration_id=${collaborationId}`);
        assert.equal(view.dialog.children[2].href, '/sessions');
        assert.equal(view.closeCalls, 0);
    }
});

test('close policy distinguishes retained manual stop, recovery, unknown, and platform login', async () => {
    const cases = [
        ['released', 'released', 1],
        ['force_released', 'force_released', 1],
        ['collaboration_ended_reconnectable', 'collaboration_ended_reconnectable', 1],
        ['reconnectable', 'reconnectable', 0],
        ['active', 'active', 0],
        [new Error('network'), 'unknown', 0],
        [401, 'signed_out', 0],
        [404, 'inaccessible', 0]
    ];
    for (const [reply, state, closeCalls] of cases) {
        const view = launch({ leaseId, openedByPlatform: true }, [reply]);
        view.state('TUNNEL_ERROR');
        await setImmediate();
        assert.equal(view.dialog.dataset.remoteOpsDesktopState, state);
        assert.equal(view.closeCalls, closeCalls);
    }
});

test('a delayed release survives the fast retry limit and temporary network loss', async () => {
    for (const context of [{ leaseId }, { leaseId, collaborationId }]) {
        const limit = context.collaborationId ? 70 : 30;
        const view = launch({ ...context, openedByPlatform: true },
            [...Array(limit).fill('ending'), new Error('offline'), 'expired']);
        view.state('DISCONNECTED');
        await setImmediate();
        for (let attempt = 1; attempt < limit; attempt++) await view.nextRead();
        await view.nextRead(30000);
        assert.equal(view.closeCalls, 0);
        assert.equal(view.dialog.dataset.remoteOpsDesktopState, 'unknown');
        view.visibility(false);
        await setImmediate();
        assert.equal(view.closeCalls, 1);
        assert.equal(view.timerCount, 0);
    }
});

test('unconfirmed outages stay bounded without release evidence', async () => {
    const view = launch({ leaseId, openedByPlatform: true }, Array(30).fill('unknown'));
    view.state('DISCONNECTED');
    await setImmediate();
    for (let attempt = 1; attempt < 30; attempt++) await view.nextRead();
    assert.equal(view.closeCalls, 0);
    assert.equal(view.timerCount, 0);
});

test('a stale response cannot close a recovered connection', async () => {
    let complete;
    const response = new Promise((resolve) => { complete = resolve; });
    const view = launch({ leaseId, openedByPlatform: true }, [() => response]);
    view.state('DISCONNECTED');
    view.state('CONNECTED');
    assert.equal(view.requests[0].options.signal.aborted, true);
    complete({ status: 200, ok: true, json: async () => ({ state: 'released' }) });
    await setImmediate();
    assert.equal(view.dialog.open, false);
    assert.equal(view.closeCalls, 0);
});

test('network restoration rechecks for a definitive release', async () => {
    const view = launch({ leaseId, openedByPlatform: true }, [new Error('network'), 'force_released']);
    view.state('TUNNEL_ERROR');
    await setImmediate();
    assert.equal(view.dialog.dataset.remoteOpsDesktopState, 'unknown');
    assert.equal(view.closeCalls, 0);
    view.online();
    await setImmediate();
    assert.equal(view.dialog.dataset.remoteOpsDesktopState, 'force_released');
    assert.equal(view.closeCalls, 1);
});

const sampleDeadline = Date.UTC(2026, 11, 7, 10, 0);

function activeFor(seconds, { deadline = sampleDeadline, canRenew = true } = {}) {
    return {
        state: 'active',
        lease_expiry: {
            server_time: new Date(deadline - seconds * 1000).toISOString(),
            expected_end_at: new Date(deadline).toISOString(),
            can_renew: canRenew
        }
    };
}

test('active desktop warns once at 10 and 2 minutes, then reads the renewed deadline', async () => {
    const view = launch({ leaseId, openedByPlatform: true }, [
        activeFor(612), activeFor(600), activeFor(570), activeFor(120),
        activeFor(1200, { deadline: sampleDeadline + 1200_000 })
    ]);
    view.state('CONNECTED');
    await setImmediate();
    assert.equal(view.warning, undefined);
    assert.equal(view.requests[0].path, `/api/v1/leases/${leaseId}/desktop-exit?include_expiry=true`);
    assert.equal(view.requests[0].options.credentials, 'same-origin');
    assert.equal(view.requests[0].options.cache, 'no-store');

    await view.nextRead(12_000);
    assert.match(view.warning.children[0].textContent, /10 分钟/);
    const renew = view.warning.children[1];
    assert.equal(renew.href, `/sessions?lease_id=${leaseId}`);
    assert.equal(renew.target, '_blank');
    assert.equal(renew.rel, 'noopener');
    assert.equal(view.dialog, undefined);
    view.warning.children[2].events.get('click')();
    await view.nextRead(30_000);
    assert.equal(view.warning, undefined);

    await view.nextRead(30_000);
    assert.match(view.warning.children[0].textContent, /2 分钟/);
    await view.nextRead(30_000);
    assert.equal(view.warning, undefined);
    assert.equal(view.closeCalls, 0);
    assert.equal(view.location, undefined);
});

test('guest warning does not offer renewal and is cleared as the collaboration closes', async () => {
    const view = launch({ leaseId, collaborationId, openedByPlatform: true }, [
        activeFor(120, { canRenew: false }), 'collaboration_ended', 'collaboration_ended'
    ]);
    view.state('CONNECTED');
    await setImmediate();
    assert.equal(view.requests[0].path,
        `/api/v1/leases/${leaseId}/desktop-exit?collaboration_id=${collaborationId}&include_expiry=true`);
    assert.match(view.warning.children[0].textContent, /2 分钟/);
    assert.deepEqual(view.warning.children.map((child) => child.href), [undefined, undefined]);
    await view.nextRead(30_000);
    assert.equal(view.warning, undefined);
    assert.equal(view.closeCalls, 0);
    view.state('DISCONNECTED');
    await setImmediate();
    assert.equal(view.dialog.dataset.remoteOpsDesktopState, 'collaboration_ended');
    assert.equal(view.closeCalls, 1);
});

test('hidden desktop cancels pending expiry reads and discards late results after resume', async () => {
    let complete;
    const stale = new Promise((resolve) => { complete = resolve; });
    const view = launch({ leaseId, openedByPlatform: true }, [() => stale, activeFor(120)]);
    view.state('CONNECTED');
    view.visibility(true);
    assert.equal(view.requests[0].options.signal.aborted, true);
    view.visibility(false);
    await setImmediate();
    const visibleWarning = view.warning;
    assert.match(visibleWarning.children[0].textContent, /2 分钟/);

    complete({ status: 200, ok: true, json: async () => activeFor(600) });
    await setImmediate();
    assert.equal(view.warning, visibleWarning);
    view.visibility(true);
    assert.equal(view.warning, undefined);
    assert.equal(view.timerCount, 0);
});

test('auth failure and network outage in an expiry read clear the warning without ending the desktop', async () => {
    const view = launch({ leaseId, openedByPlatform: false }, [
        activeFor(600), new Error('offline'), activeFor(120), 401
    ]);
    view.state('CONNECTED');
    await setImmediate();
    assert.match(view.warning.children[0].textContent, /10 分钟/);
    await view.nextRead(30_000);
    assert.equal(view.warning, undefined);
    view.online();
    await setImmediate();
    assert.match(view.warning.children[0].textContent, /2 分钟/);
    await view.nextRead(30_000);
    assert.equal(view.warning, undefined);
    assert.equal(view.dialog, undefined);
    assert.equal(view.closeCalls, 0);
    assert.equal(view.timerCount, 0);
});

test('a response arriving after its deadline cannot show an upcoming-expiry notice', async () => {
    const view = launch({ leaseId, openedByPlatform: true }, [activeFor(1)]);
    view.state('CONNECTED');
    view.elapse(1200);
    await setImmediate();
    assert.equal(view.warning, undefined);
    assert.equal(view.dialog, undefined);
    assert.equal(view.closeCalls, 0);
});
