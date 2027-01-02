'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const status = { textContent: '' };
const button = { disabled: false, closest: function () { return null; } };
const selectors = [];

const context = {
    console: console,
    CSS: { escape: String },
    showConfirmModal: function () {},
    document: {
        addEventListener: function () {},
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

    await context.retryTranscription(7, button);
    assert.equal(status.textContent, 'Busy.', "the error reaches the book's row");
    assert.equal(button.disabled, false);
    console.log('transcription job action JS checks passed');
})().catch(function (error) {
    console.error(error);
    process.exitCode = 1;
});
