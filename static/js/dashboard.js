/* PageKeeper — Dashboard JS */

function initDashboard() {
    const reading = new Map(Array.from(document.querySelectorAll('[data-recent-id]'))
        .map(card => [card.dataset.recentId, card]));

    function refreshDashboard() {
        fetch('/api/status' + '?ids=' + Array.from(reading.keys()).join(','))
            .then(r => { if (!r.ok) throw new Error(r.status); return r.json(); })
            .then(data => {
                (data?.mappings || []).forEach(book => {
                    const card = reading.get(String(book.id));
                    if (!card) return;
                    card.querySelector('.progress-percent').textContent = book.unified_progress.toFixed(0) + '%';
                    card.querySelector('.progress-bar-fill').style.width = book.unified_progress + '%';
                });
            })
            .catch(err => { console.error('Failed to refresh dashboard:', err); })
            .finally(() => setTimeout(refreshDashboard, 30000));
    }
    if (reading.size) setTimeout(refreshDashboard, 30000);

    const _RELOAD_KEY = 'pk_emptyReloadAttempts';
    function _getReloadAttempts() {
        return parseInt(sessionStorage.getItem(_RELOAD_KEY) || '0', 10);
    }
    function _setReloadAttempts(n) {
        sessionStorage.setItem(_RELOAD_KEY, String(n));
    }
    function pollProcessingStatus() {
        const processingSection = document.getElementById('processing-section');
        if (!processingSection) return;

        fetch('/api/processing-status')
            .then(r => { if (!r.ok) throw new Error(r.status); return r.json(); })
            .then(data => {
                if (typeof data !== 'object' || data === null) return;
                const ids = Object.keys(data);
                if (ids.length === 0) {
                    const attempts = _getReloadAttempts();
                    if (attempts < 3) {
                        _setReloadAttempts(attempts + 1);
                        setTimeout(() => location.reload(), 2000);
                    } else {
                        setTimeout(pollProcessingStatus, 5000);
                    }
                    return;
                }
                _setReloadAttempts(0);

                let anyStillProcessing = false;
                let shouldReload = false;
                for (const bookId of ids) {
                    const info = data[bookId];
                    const card = processingSection.querySelector(`.book-card[data-book-id="${CSS.escape(bookId)}"]`);
                    if (!card) continue;

                    const cardStatus = card.dataset.status;
                    if (info.status === 'active' || cardStatus !== info.status) {
                        shouldReload = true;
                        break;
                    }

                    // Cancelled and permanently failed jobs only change through a user action, which reloads.
                    if (info.status !== 'failed_permanent' && info.status !== 'transcription_cancelled') {
                        anyStillProcessing = true;
                    }

                    if (info.status === 'processing') {
                        const progress = card.querySelector('progress');
                        if (progress) {
                            if (info.job_progress === null) progress.removeAttribute('value');
                            else progress.value = Math.max(0, Math.min(100, Number(info.job_progress)));
                        }
                        const phase = card.querySelector('[data-job-phase]');
                        if (phase && info.job_phase && phase.textContent !== info.job_phase) {
                            phase.textContent = info.job_phase;
                        }
                    }
                }

                if (!shouldReload) {
                    const processingCards = processingSection.querySelectorAll('.book-card');
                    for (const card of processingCards) {
                        if (!data[card.dataset.bookId]) {
                            shouldReload = true;
                            break;
                        }
                    }
                }

                if (shouldReload) {
                    location.reload();
                    return;
                }

                if (anyStillProcessing) {
                    setTimeout(pollProcessingStatus, 5000);
                }
            })
            .catch(() => setTimeout(pollProcessingStatus, 5000));
    }

    if (document.querySelector('#processing-section .book-card')) {
        setTimeout(pollProcessingStatus, 5000);
    }
}

function syncNow(bookId, btn) {
    btn.disabled = true;
    const originalText = btn.textContent;
    btn.textContent = "...";

    fetch('/api/sync-now/' + encodeURIComponent(bookId), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' }
    }).then(response => response.json())
        .then(data => {
            if (data.success) {
                if (data.reload) {
                    reloadAfterReadingChange(data);
                    return;
                }
                btn.textContent = "OK";
                setTimeout(() => {
                    btn.textContent = originalText;
                    btn.disabled = false;
                }, 2000);
            } else {
                btn.textContent = "Err";
                setTimeout(() => {
                    btn.textContent = originalText;
                    btn.disabled = false;
                }, 2000);
            }
        }).catch(error => {
            console.error('Error:', error);
            btn.textContent = "Err";
            setTimeout(() => {
                btn.textContent = originalText;
                btn.disabled = false;
            }, 2000);
        });
}

function resumeBook(bookId, btn) {
    btn.disabled = true;
    const originalText = btn.textContent;
    btn.textContent = "...";

    fetch('/api/resume/' + encodeURIComponent(bookId), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' }
    }).then(response => response.json())
        .then(data => {
            if (data.success) {
                btn.textContent = "OK";
                reloadAfterReadingChange(data);
            } else {
                btn.textContent = "Err";
                setTimeout(() => {
                    btn.textContent = originalText;
                    btn.disabled = false;
                }, 2000);
            }
        }).catch(error => {
            console.error('Error:', error);
            btn.textContent = "Err";
            setTimeout(() => {
                btn.textContent = originalText;
                btn.disabled = false;
            }, 2000);
        });
}

function retryTranscription(bookId, btn) {
    return updateTranscriptionJob('/api/retry-transcription/', bookId, btn);
}

function cancelTranscription(bookId, btn) {
    const title = document.querySelector(`.book-card[data-book-id="${CSS.escape(String(bookId))}"] .book-title`);
    const name = title ? '"' + title.textContent.replace(/\s+/g, ' ').trim() + '"' : 'This book';
    PKModal.confirm({
        title: 'Cancel transcription?',
        message: name + ' stays in PageKeeper and keeps any earlier alignment. Saved transcription progress is discarded, so starting again begins from the first audio part.',
        confirmLabel: 'Cancel transcription',
        onConfirm: () => updateTranscriptionJob('/api/cancel-transcription/', bookId, btn)
    });
}

async function updateTranscriptionJob(endpoint, bookId, btn) {
    const status = document.querySelector(`.book-card[data-book-id="${CSS.escape(String(bookId))}"] [data-job-action-status]`);
    const showError = message => {
        if (status) status.textContent = message || 'Could not update transcription. Try again.';
    };
    btn.disabled = true;
    try {
        const response = await fetch(endpoint + encodeURIComponent(bookId), {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' }
        });
        const data = await response.json();
        if (data.success) window.location.reload();
        else showError(data.error);
    } catch {
        showError();
    } finally {
        btn.disabled = false;
    }
}
