"""Push-only adapter. Hardcover receives percentages and never participates in leader election."""

from src.services.hardcover_service import HardcoverService
from src.sync_clients.sync_client_interface import SyncClient


class HardcoverSyncClient(SyncClient):
    accepts_unaligned_progress = True

    def __init__(self, hardcover_service: HardcoverService):
        super().__init__(None)
        self.hardcover_service = hardcover_service

    def is_configured(self):
        return self.hardcover_service.is_configured()

    def check_connection(self):
        return self.hardcover_service.hardcover_client.check_connection()

    def can_be_leader(self):
        return False

    def get_service_state(self, book, prev_state, title_snip="", bulk_context=None):
        return None

    def get_text_from_current_state(self, book, state):
        return None

    def update_progress(self, book, request):
        return self.hardcover_service.push_progress(book, request.locator_result.percentage)

    def retry_pending(self, book_id):
        self.hardcover_service.retry_pending(book_id)
