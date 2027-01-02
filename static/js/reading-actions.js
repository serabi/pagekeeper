/* Shared by the dashboard and book detail page. */
function showReadingDelivery(data, onClose) {
    const warnings = [];
    if (data.hardcover_pending) warnings.push('Hardcover sync is pending. PageKeeper will retry automatically.');
    if (data.hardcover_protected) warnings.push('The latest Hardcover read is finished or has changed. Its progress was left alone.');
    if (data.delete_skipped) warnings.push('The mapping was kept.');
    if (data.failed_clients?.length) warnings.push('Could not sync with ' + data.failed_clients.join(', ') + '.');
    if (warnings.length) {
        PKModal.alert({title: 'Saved in PageKeeper', message: warnings.join(' '), onClose});
    } else if (onClose) {
        onClose();
    }
}

function reloadAfterReadingChange(data) {
    showReadingDelivery(data, () => location.reload());
}

function startReread(bookId, unlinkBookFusion = false) {
    PKModal.confirm({
        title: 'Read Again',
        message: unlinkBookFusion
            ? 'Start at 0% and reset other readers? PageKeeper will unlink BookFusion progress and keep your place there, your journal and previous Hardcover reads.'
            : 'Start at 0% and reset connected readers? Your journal and previous Hardcover reads will be kept.',
        confirmLabel: 'Read Again',
        onConfirm: async function() {
            try {
                const response = await fetch('/api/reading/book/' + encodeURIComponent(bookId) + '/reread', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ unlink_bookfusion: unlinkBookFusion }),
                });
                const data = await response.json();
                if (!data.success) {
                    PKModal.alert({ title: 'Could not start a new read', message: data.error });
                    return;
                }
                reloadAfterReadingChange(data);
            } catch {
                PKModal.alert({ title: 'Error', message: 'Could not start a new read.' });
            }
        }
    });
}
