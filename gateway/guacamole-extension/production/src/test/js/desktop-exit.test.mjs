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
            children.forEach((child) => { child.isConnected = true; });
            this.children.push(...children);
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
    const body = element();
    body.classList.remove = body.classList.delete.bind(body.classList);
    const document = { body, createElement: element };
    const directive = { templateUrl: 'original.html', controller: ['$scope', '$injector', '$element', () => {}] };
    const moduleCalls = [];
    let timerId = 0;
    let closeCalls = 0;
    let location;
    let clientState = 'IDLE';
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
            return { status: 200, ok: true, json: async () => ({ state: result }) };
        }
    };

    runInNewContext(script, { window: browser, document, angular, AbortController });
    return {
        body, directive, requests, moduleCalls, handlers, storage,
        get closeCalls() { return closeCalls; },
        get location() { return location; },
        get dialog() { return body.children[0]; },
        state(next) { clientState = next; watch(); },
        online() { windowEvents.get('online')(); },
        async nextRead() {
            const retry = [...timers].find(([, timer]) => timer.delay === 2000);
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

test('healthy desktop preserves native prompts and does not poll', () => {
    const view = launch({ leaseId, openedByPlatform: true });
    view.state('WAITING');
    view.state('CONNECTED');
    assert.equal(view.requests.length, 0);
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
