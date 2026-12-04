"""Static Android scheduling/output contract; not device acceptance."""
from pathlib import Path
import unittest

SOURCE = Path(__file__).resolve().parents[2] / "android/app/src/main/java/com/arthexis/gwayremote/features/requests/OperatorRequestNotifications.kt"


class OperatorNotifierContract(unittest.TestCase):
    def setUp(self):
        self.source = SOURCE.read_text()

    def test_restart_preserves_unique_work_and_notification_identity(self):
        for fragment in ('enqueueUniquePeriodicWork(PERIODIC, ExistingPeriodicWorkPolicy.KEEP',
                         'enqueueUniqueWork(NOW, ExistingWorkPolicy.KEEP',
                         'private const val TAG = "operator-requests"',
                         'private const val ID = 31', 'manager.notify(TAG, ID, notice)',
                         '.setOnlyAlertOnce(true)', '.cancel(TAG, ID)'):
            self.assertIn(fragment, self.source)

    def test_polling_constraints_and_stale_identity_guard(self):
        for fragment in ('PeriodicWorkRequestBuilder<OperatorRequestWorker>(15, TimeUnit.MINUTES)',
                         'setRequiredNetworkType(NetworkType.CONNECTED)',
                         'private companion object { val lock = Mutex() }',
                         'override suspend fun doWork(): Result = lock.withLock',
                         'RequestNoticeDecision.CLEAR -> OperatorRequestNotifications.clear(context)',
                         'if (e.status in setOf(401, 403, 404))',
                         'catch (e: CancellationException) { throw e }'):
            self.assertIn(fragment, self.source)
        fetch = self.source.index('pendingOperatorRequests(OperatorRequestTransport(token))')
        guard = self.source.index('requestNoticeDecision(token, currentToken, page.items.isNotEmpty())', fetch)
        output = self.source.index('RequestNoticeDecision.CLEAR ->', guard)
        self.assertLess(fetch, guard)
        self.assertLess(guard, output)
