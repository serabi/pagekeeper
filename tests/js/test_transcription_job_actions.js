'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const status = { textContent: '' };
const button = { disabled: false, closest: function () { return null; } };
const selectors = [];
const keydownHandlers = [];
let panelClosed = 0;

const context = {
    console: console,
    CSS: { escape: String },
    showConfirmModal: function () {},
    document: {
        addEventListener: function (event, handler) {
            if (event === 'keydown') keydownHandlers.push(handler);
        },
        getElementById: function () { return null; },
        querySelector: function (selector) {
            selectors.push(selector);
            return selector === '.book-card[data-book-id="7"] [data-job-action-status]' ? status : null;
        }
    },
    fetch: function () {
        return Promise.resolve({ json: function () { return Promise.resolve({ success: false, error: 'Busy.' }); } });
    },
    window: { location: { reload: function () { throw new Error('must not reload on error'); } } }
};

(async function () {
    vm.runInNewContext(fs.readFileSync('static/js/dashboard.js', 'utf8'), context);
    const closeActionPanel = context.closeActionPanel;
    context.closeActionPanel = function () { panelClosed += 1; };

    await context.retryTranscription(7, button);
    assert.equal(status.textContent, 'Busy.', 'the error reaches the card even when the menu lives in the action panel');
    assert.equal(panelClosed, 1, 'the action panel closes so the error is visible');
    assert.equal(button.disabled, false);
    keydownHandlers.forEach(function (handler) { handler({ key: 'Escape', defaultPrevented: true }); });
    assert.equal(panelClosed, 1, 'Escape handled by the confirmation leaves the action panel open');
    keydownHandlers.forEach(function (handler) { handler({ key: 'Escape', defaultPrevented: false }); });
    assert.equal(panelClosed, 2, 'Escape closes the action panel after the confirmation is gone');

    let expanded, focused;
    const firstAction = { focus: function () { focused = 'action'; } };
    const submenu = { style: {} };
    const panelBody = {
        firstChild: null,
        querySelector: function (selector) {
            return selector.includes('button') ? firstAction : submenu;
        }
    };
    const sheet = { style: {} };
    const panel = {
        style: {},
        classList: { add: function () {}, remove: function () {} },
        querySelector: function () { return sheet; }
    };
    const dropdown = {
        firstChild: null,
        closest: function () { return { querySelector: function () { return trigger; } }; }
    };
    const trigger = {
        closest: function () { return { querySelector: function () { return dropdown; } }; },
        setAttribute: function (_, value) { expanded = value; },
        focus: function () { focused = 'trigger'; }
    };
    context.document.getElementById = function (id) { return id === 'action-panel' ? panel : panelBody; };
    context.window.innerWidth = 390;
    context.openActionPanel(trigger);
    assert.equal(expanded, 'true');
    assert.equal(focused, 'action', 'opening focuses the first action');
    closeActionPanel();
    assert.equal(expanded, 'false');
    assert.equal(focused, 'trigger', 'closing returns focus to the trigger');
    console.log('transcription job action JS checks passed');
})().catch(function (error) {
    console.error(error);
    process.exitCode = 1;
});
