package com.andrin.examcountdown.reminder

import android.Manifest
import android.app.Application
import android.app.NotificationManager
import androidx.test.core.app.ApplicationProvider
import androidx.work.Configuration
import androidx.work.Data
import androidx.work.WorkInfo
import androidx.work.WorkManager
import androidx.work.WorkerFactory
import androidx.work.WorkerParameters
import androidx.work.impl.utils.taskexecutor.WorkManagerTaskExecutor
import com.andrin.examcountdown.data.ExamRepository
import com.andrin.examcountdown.data.QuietHoursConfig
import com.andrin.examcountdown.model.Exam
import com.andrin.examcountdown.worker.ExamReminderWorker
import java.time.Instant
import java.time.ZoneId
import java.util.UUID
import java.util.concurrent.Executor
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class)
class QuietHoursDeliveryTest {
    private val app = ApplicationProvider.getApplicationContext<Application>()
    private val notificationManager get() = app.getSystemService(NotificationManager::class.java)

    @Before
    fun allowSyntheticNotifications() {
        shadowOf(app).grantPermissions(Manifest.permission.POST_NOTIFICATIONS)
        notificationManager.cancelAll()
        if (!WorkManager.isInitialized()) {
            WorkManager.initialize(app, Configuration.Builder().build())
        }
    }

    @Test fun workDeliveredDuringQuietHoursDoesNotNotifyImmediately() = runBlocking {
        val exam = deliver(enabled = true)
        assertEquals("Late work must not notify during the current quiet window", 0, notificationManager.activeNotifications.size)
        assertEquals(1, pending(exam.id))
        runWorker(exam)
        assertEquals(1, pending(exam.id))
        ExamReminderScheduler.clearStoredExamReminders(app, exam.id)
        assertEquals(0, pending(exam.id))
    }

    @Test fun noCatchUpNotificationIsQueuedWhenQuietHoursEndAfterTheExam() = runBlocking {
        val exam = deliver(enabled = true, startsInMinutes = 45)
        assertEquals(0, notificationManager.activeNotifications.size)
        assertEquals(0, pending(exam.id))
    }

    @Test fun theSameWorkCanStillNotifyWithQuietHoursDisabled() = runBlocking {
        deliver(enabled = false)
        assertEquals(1, notificationManager.activeNotifications.size)
    }

    private fun pending(examId: String): Int = WorkManager.getInstance(app)
        .getWorkInfosByTag(ExamReminderScheduler.quietDeliveryTag(examId))
        .get(10, TimeUnit.SECONDS)
        .count { it.state == WorkInfo.State.ENQUEUED }

    private suspend fun deliver(enabled: Boolean, startsInMinutes: Long = 240): Exam {
        val repository = ExamRepository(app)
        val now = System.currentTimeMillis()
        val localNow = Instant.ofEpochMilli(now).atZone(ZoneId.systemDefault())
        val minute = localNow.hour * 60 + localNow.minute
        repository.saveQuietHours(QuietHoursConfig(
            enabled = enabled,
            startMinutesOfDay = Math.floorMod(minute - 10, 1440),
            endMinutesOfDay = (minute + 120) % 1440
        ))
        val exam = Exam(id = "quiet-delivery-" + UUID.randomUUID(), title = "Fiktive Prüfung",
            startsAtEpochMillis = now + startsInMinutes * 60_000L, reminderMinutesBefore = 30)
        repository.addExam(exam)
        assertEquals(exam.startsAtEpochMillis, repository.readSnapshotForReminder().single { it.id == exam.id }.startsAtEpochMillis)
        runWorker(exam)
        return exam
    }

    private suspend fun runWorker(exam: Exam) {
        val data = Data.Builder().putString(ExamReminderWorker.KEY_EXAM_ID, exam.id)
            .putLong(ExamReminderWorker.KEY_STARTS_AT, exam.startsAtEpochMillis).build()
        val executor = Executor { it.run() }
        val parameters = WorkerParameters(
            UUID.randomUUID(), data, emptyList(), WorkerParameters.RuntimeExtras(), 0, 0,
            executor, WorkManagerTaskExecutor(executor), WorkerFactory.getDefaultWorkerFactory(),
            { _, _, _ -> error("No progress update expected") },
            { _, _, _ -> error("No foreground transition expected") }
        )
        ExamReminderWorker(app, parameters).doWork()
    }
}
