package net.oxog.phonebox.deskpanel

import android.app.Activity
import android.app.AlertDialog
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.view.WindowManager
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import androidx.annotation.RequiresApi
import org.json.JSONObject
import java.util.UUID

/** Native trusted UI. WebView cannot provide commands, approvals or signed bytes. */
@RequiresApi(Build.VERSION_CODES.R)
internal class IccCodexPanel(
    private val activity: Activity, private val link: AgentLink, private val pc: AgentLink.Pc,
    private val authorized: () -> Boolean, private val unlock: () -> Unit,
) {
    private val handler = Handler(Looper.getMainLooper())
    private val content = LinearLayout(activity).apply {
        orientation = LinearLayout.VERTICAL
        val p = (16 * resources.displayMetrics.density).toInt()
        setPadding(p,p,p,p)
    }
    private val status = TextView(activity).apply { text = "Войдите как оператор и укажите узел из конфигурации ICC." }
    private val nodeInput = EditText(activity).apply { hint = "ID узла"; setSingleLine(true) }
    private val prompt = EditText(activity).apply {
        hint = "Задание Codex"; maxLines = 6
        imeOptions = imeOptions or android.view.inputmethod.EditorInfo.IME_FLAG_NO_PERSONALIZED_LEARNING
        inputType = android.text.InputType.TYPE_CLASS_TEXT or android.text.InputType.TYPE_TEXT_FLAG_MULTI_LINE or android.text.InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS
    }
    private val answer = TextView(activity)
    private val approvals = LinearLayout(activity).apply { orientation = LinearLayout.VERTICAL }
    private val buttons = mutableListOf<Button>()
    private var dialog: AlertDialog? = null
    private var modal: AlertDialog? = null
    val showing: Boolean get() = dialog?.isShowing == true
    private var node = ""
    private var epoch: String? = null
    private var enabled = false
    private var modelSelectionSupported = false
    private var selectedModel: String? = null
    private var selectedEffort: String? = null
    private var selectionDeadline = 0L
    private val modelLabel = TextView(activity).apply { text = "Модель и effort: настройки Codex" }
    private var project: String? = null
    private var thread: String? = null
    private var turn: String? = null
    private var active = false
    private var uncertain = false
    private var busy = false
    private var cursor = 0L
    private var pending: Pending? = null
    private val cards = linkedMapOf<String, JSONObject>()
    private val mutations = CodexReceipt.mutations
    private val store = CodexCheckpointStore(activity,pc.id)
    private var storageFailed = false
    private var ready = false
    private var caughtUp = false
    private var operatorWasAuthorized = false
    private val sessionAlerts = IccSessionAlerts()
    private var noticesEnabled = false
    private var noticeGeneration = 0L
    private var noticeDue = 0L
    private val noticeStatus = TextView(activity).apply { text = "Уведомления сеанса: выключены" }
    private data class Pending(val id: String, val method: String, val success: (JSONObject) -> Unit)
    private val tick = object : Runnable {
        override fun run() {
            if (!showing) return
            val operatorAuthorized = authorized()
            if (!operatorAuthorized) {
                if (operatorWasAuthorized) status.text = "Вход оператора истёк. Войдите снова."
                if (cards.isNotEmpty()) { cards.clear(); renderCards() }
                modal?.dismiss()
                if (noticesEnabled) stopSessionNotices()
            } else {
                if (!operatorWasAuthorized) showOperatorReady()
                if (!busy && pending == null && modal?.isShowing != true) {
                    if (noticesEnabled && SystemClock.elapsedRealtime() >= noticeDue) pollSessionNotices()
                    else if (ready && epoch != null) events()
                }
            }
            operatorWasAuthorized = operatorAuthorized
            handler.postDelayed(this, 4000)
        }
    }

    fun operatorCredentialResult(confirmed: Boolean) {
        if (!showing) return
        operatorWasAuthorized = false
        if (confirmed) showOperatorReady()
        else status.text = "Вход не подтверждён. Нажмите «Вход оператора» и подтвердите блокировку экрана."
    }

    private fun showOperatorReady() {
        status.text = when {
            pending != null -> "Вход выполнен. Проверьте исход предыдущей заявки."
            !ready -> "Вход выполнен. Укажите ID узла и нажмите «Подключиться к узлу»."
            !enabled -> "Вход выполнен. Узел подключён в режиме чтения."
            uncertain -> "Вход выполнен. Проверьте состояние предыдущей задачи."
            active -> "Вход выполнен. Задание выполняется."
            project == null -> "Вход выполнен. Нажмите «Проекты» и выберите проект."
            thread == null -> "Вход выполнен. Нажмите «Новая сессия»."
            else -> "Вход выполнен. Можно отправить задание."
        }
    }

    private fun canSubmitTask(): Boolean {
        status.text = when {
            !authorized() -> "Сначала выполните вход оператора."
            storageFailed -> "Ошибка журнала. Отправка заданий остановлена."
            pending != null -> "Сначала проверьте исход предыдущей заявки."
            !ready -> "Сначала подключитесь к узлу."
            !enabled -> "Этот узел доступен только для чтения."
            uncertain -> "Проверьте состояние предыдущей задачи."
            active -> "Дождитесь завершения активного задания."
            !caughtUp -> "Дождитесь синхронизации событий и нажмите ещё раз."
            else -> return true
        }
        return false
    }

    fun show() {
        restore()
        content.addView(status)
        content.addView(nodeInput)
        button("Вход оператора") {
            status.text = "Подтвердите вход в системном окне Android."
            unlock()
        }
        button("Подключиться к узлу") {
            if (pending != null) { status.text = "Сначала проверьте исход предыдущей заявки"; return@button }
            val requested = nodeInput.text.toString().trim()
            if (!requested.matches(Regex("[A-Za-z0-9_-]{1,128}"))) { status.text = "Некорректный ID узла"; return@button }
            if (requested != node && epoch != null) {
                status.text = "Сначала освободите предыдущий узел через кнопку смены узла."; return@button
            }
            node = requested
            request("connection", JSONObject()) { result ->
                val next = result.getString("epoch")
                require(next.matches(Regex("[a-f0-9]{32}")))
                if (epoch != null && epoch != next) {
                    thread = null; turn = null; active = false; uncertain = false; project = null
                    cursor = 0; cards.clear(); answer.text = "Эпоха изменилась. Старые задачи: состояние неизвестно.\n"
                }
                epoch = next
                enabled = result.getBoolean("turns_enabled")
                modelSelectionSupported = result.optBoolean("model_selection")
                clearModelSelection()
                ready = true; caughtUp = false; cursor = 0; cards.clear()
                if (!persist()) return@request
                status.text = if (enabled) "Подключено. Изменения разрешены политикой узла." else "Подключено. Только чтение."
                renderCards()
            }
        }
        button("Освободить узел для переключения") {
            if (!authorized() || busy || active || uncertain || pending != null || storageFailed) {
                status.text = "Смена узла разрешена только после подтверждённого завершения"; return@button
            }
            confirm("Сменить узел?", "Сессия на сервере останется существовать. Локальный контекст будет закрыт.") {
                try { store.clearIdle() } catch (_: Exception) { storageFailed = true; status.text = "Ошибка журнала"; return@confirm }
                node = ""; epoch = null; project = null; thread = null; turn = null; ready = false; enabled = false; caughtUp = false; cursor = 0
                clearModelSelection(); modelSelectionSupported = false
                nodeInput.text.clear(); answer.text = ""; cards.clear(); renderCards(); status.text = "Выберите другой узел"
            }
        }
        button("Проекты") { request("projects") { result ->
            val a = result.getJSONArray("projects")
            choose("Проекты", (0 until a.length()).map { a.getString(it) }) {
                if (active || uncertain) { status.text = "Сначала завершите текущую задачу"; return@choose }
                project = it; thread = null; turn = null; caughtUp = false; cursor = 0; cards.clear(); renderCards()
                if (persist()) status.text = "Проект: " + it
            }
        } }
        button("Сессии проекта") { sessions(null) }
        button("Аккаунт и лимиты") { request("account") { account ->
            request("limits") { limits -> info("Аккаунт и лимиты (на момент запроса)", account.toString(2) + "\n\n" + limits.toString(2)) }
        } }
        button("История активности Codex") { activityHistory(null) }
        button("Центр событий ICC") { activityHistory(null,combined = true) }
        content.addView(noticeStatus)
        val backgroundStatus = TextView(activity).apply {
            text = if (IccBackgroundMonitor.enabled(activity,pc)) "Фоновый мониторинг: включён"
                else "Фоновый мониторинг: выключен"
        }
        content.addView(backgroundStatus)
        button("Фоновый мониторинг инфраструктуры") {
            if (IccBackgroundMonitor.enabled(activity,pc)) {
                IccBackgroundMonitor.disable(activity)
                backgroundStatus.text = "Фоновый мониторинг: выключен"
            } else if (!authorized()) backgroundStatus.text = "Сначала войдите как оператор"
            else if (!IccBackgroundMonitor.allowed(activity)) {
                IccSessionNotification.requestPermission(activity)
                backgroundStatus.text = "Разрешите уведомления Android и включите повторно"
            } else {
                confirm("Включить фоновый мониторинг?",
                    "Приложение будет периодически проверять существующую панель мониторинга (от 15 минут, по расписанию Android). " +
                    "Без доступа к управлению и Codex. Работает после закрытия панели; доставка не гарантируется.") {
                    backgroundStatus.text = if (IccBackgroundMonitor.enable(activity,pc))
                        "Фоновый мониторинг: включён (от 15 минут)"
                    else "Не удалось включить фоновый мониторинг"
                }
            }
        }
        button("Остановить фоновый мониторинг") {
            IccBackgroundMonitor.disable(activity)
            backgroundStatus.text = "Фоновый мониторинг: выключен"
        }
        button("Подключить фоновые уведомления Codex") {
            if (!authorized()) { status.text = "Сначала войдите как оператор"; return@button }
            if (!IccBackgroundMonitor.enabled(activity,pc)) {
                status.text = "Сначала включите фоновый мониторинг"; return@button
            }
            val field = EditText(activity).apply {
                hint = "Отдельный код уведомлений от владельца"
                setSingleLine(true)
                inputType = android.text.InputType.TYPE_CLASS_TEXT or android.text.InputType.TYPE_TEXT_VARIATION_PASSWORD
                filters = arrayOf(android.text.InputFilter.LengthFilter(64))
                importantForAutofill = android.view.View.IMPORTANT_FOR_AUTOFILL_NO
                isSaveEnabled = false
            }
            val enrollment = AlertDialog.Builder(activity).setTitle("Фоновые уведомления Codex")
                .setMessage("Только отдельный выданный владельцем код уведомлений. Не вводите пароль или ключ оператора.")
                .setView(field).setPositiveButton("Сохранить") { _, _ ->
                    val token = field.text.toString()
                    field.text.clear()
                    if (showing && authorized() && !busy) {
                        status.text = if (IccBackgroundMonitor.enrollNotice(activity,pc,token))
                            "Код сохранён; доступ проверится при фоновом опросе"
                        else "Код не сохранён"
                    }
                }.setNegativeButton("Отмена",null).create()
            enrollment.setOnDismissListener { field.text.clear() }
            present(enrollment)
        }
        button("Проверить настройку уведомлений Codex") {
            status.text = if (IccBackgroundMonitor.hasNotice(activity,pc))
                "Код уведомлений сохранён локально; серверный доступ не подтверждён"
                else "Код уведомлений отсутствует или удалён"
        }
        button("Удалить код уведомлений Codex") {
            IccBackgroundMonitor.clearNotice(activity)
            status.text = "Код уведомлений удалён с планшета"
        }
        button("Включить / выключить уведомления сеанса") {
            if (noticesEnabled) stopSessionNotices()
            else if (!authorized()) noticeStatus.text = "Сначала войдите как оператор"
            else if (!IccSessionNotification.allowed(activity)) {
                IccSessionNotification.requestPermission(activity)
                noticeStatus.text = "Разрешите уведомления в Android и включите их повторно"
            } else {
                sessionAlerts.reset(); noticeGeneration++; noticesEnabled = true; noticeDue = 0
                noticeStatus.text = "Уведомления: только в открытом авторизованном сеансе"
                if (!busy && pending == null) pollSessionNotices()
            }
        }
        content.addView(modelLabel)
        button("Доступные модели и effort") { models(null) }
        button("Использовать текущие настройки Codex") { clearModelSelection() }
        button("Новая сессия") {
            if (!canSubmitTask()) return@button
            val p = project ?: run { status.text = "Сначала выберите проект."; return@button }
            confirm("Создать новую сессию?", "Узел: " + node + "\nПроект: " + p + "\nСуществующая CLI-сессия не захватывается.") {
                request("new", JSONObject().put("project", p)) { r ->
                    thread = r.getString("thread"); turn = null; active = false
                    answer.text = "Сессия: " + thread + "\n"; status.text = "Сессия создана"
                }
            }
        }
        content.addView(prompt)
        button("Отправить задание") {
            if (!canSubmitTask()) return@button
            val t = thread ?: run { status.text = "Сначала создайте сессию."; return@button }
            val text = prompt.text.toString()
            if (text.isBlank() || text.length > 32768) {
                status.text = "Введите задание длиной до 32 768 символов."
                return@button
            }
            val model = selectedModel; val effort = selectedEffort
            if (model != null && (!modelSelectionSupported || effort == null || SystemClock.elapsedRealtime() >= selectionDeadline)) {
                status.text = "Каталог устарел. Повторно выберите модель и effort или явно используйте текущие настройки."; return@button
            }
            val params = JSONObject().put("thread",t).put("text",text).apply { if (model != null) put("model",model).put("effort",effort) }
            confirm("Отправить задание?", "Узел: " + node + "\nСессия: " + t + "\nМодель и effort: " +
                (if (model == null) "текущие настройки Codex" else "$model · $effort") + "\n\n" + text) {
                if (model != null && SystemClock.elapsedRealtime() >= selectionDeadline) { status.text = "Каталог устарел; выберите модель снова"; return@confirm }
                request("send", params) { r ->
                    turn = r.getString("turn"); active = true
                    append("Вы: " + text + "\n"); prompt.text.clear()
                }
            }
        }
        button("Уточнить активное задание") {
            val t = thread ?: return@button
            val u = turn ?: return@button
            val text = prompt.text.toString()
            if (!enabled || !active || uncertain || !ready || !caughtUp || text.isBlank() || text.length > 32768) return@button
            confirm("Уточнить задание?", "Узел: " + node + "\nСессия: " + t + "\nTurn: " + u + "\n\n" + text) {
                request("steer", JSONObject().put("thread",t).put("turn",u).put("text",text)) { r ->
                    turn = r.getString("turn"); append("Уточнение: " + text + "\n"); prompt.text.clear()
                }
            }
        }
        button("Запросить остановку") {
            val t = thread ?: return@button
            val u = turn ?: return@button
            if (!enabled || !active || uncertain || !ready || !caughtUp) return@button
            confirm("Остановить задание?", "Узел: " + node + "\nСессия: " + t + "\nTurn: " + u) {
                request("interrupt", JSONObject().put("thread",t).put("turn",u)) {
                    status.text = "Запрос остановки принят. Ожидается событие завершения."
                }
            }
        }
        button("Проверить исход заявки (без повтора)") { recover() }
        button("Снять ожидание запроса чтения") {
            val job = pending ?: return@button
            if (job.method in mutations) { status.text = "Изменяющую заявку нельзя сбросить"; return@button }
            pending = null; status.text = "Ожидание чтения снято; новый запрос не является повтором действия"
        }
        button("Обновить события") { events() }
        content.addView(approvals)
        content.addView(answer)
        dialog = AlertDialog.Builder(activity).setTitle("ICC · Codex")
            .setView(ScrollView(activity).apply { addView(content) })
            .setNegativeButton("Закрыть",null).setCancelable(false).create()
        dialog!!.setOnDismissListener {
            stopSessionNotices()
            handler.removeCallbacks(tick); modal?.dismiss(); cards.clear(); answer.text = ""; prompt.text.clear()
        }
        dialog!!.show()
        dialog!!.window?.addFlags(WindowManager.LayoutParams.FLAG_SECURE)
        dialog!!.getButton(AlertDialog.BUTTON_NEGATIVE).setOnClickListener {
            if (busy || pending?.method in mutations) {
                status.text = "Сначала получите результат изменяющей заявки. Отключение экрана не останавливает Codex."
            } else dialog?.dismiss()
        }
        handler.postDelayed(tick,4000)
    }
    fun closeForDestroy() {
        stopSessionNotices()
        handler.removeCallbacks(tick)
        modal?.dismiss()
        dialog?.dismiss()
    }

    private fun restore() {
        try {
            val c = store.load() ?: return
            node = c.node; epoch = c.epoch; project = c.project; thread = c.thread
            turn = c.turn; active = c.active; uncertain = c.uncertain
            nodeInput.setText(node)
            if (c.pending != null) {
                val receipt = c.pending
                pending = Pending(receipt.id,receipt.method) { result ->
                    // No original prompt/card is retained. Only reconstruct verified result identifiers.
                    when (receipt.method) {
                        "new" -> { thread = result.getString("thread"); turn = null; active = false }
                        "send","steer" -> { turn = result.getString("turn"); active = true }
                        "interrupt","decision" -> Unit
                    }
                    status.text = "Исход сохранённой заявки получен. Подключитесь к узлу для проверки состояния."
                }
                status.text = "Найдена незавершённая заявка " + receipt.id + ". Войдите и проверьте исход без повтора."
            } else {
                status.text = "Сохранён контекст " + node + ". Войдите и подключитесь для сверки эпохи и событий."
            }
        } catch (_: Exception) {
            storageFailed = true
            status.text = "Журнал недоступен или повреждён. Управление заблокировано до ручной сверки."
        }
    }

    private fun persist(): Boolean {
        if (storageFailed) return false
        val e = epoch ?: return false
        return try {
            val p = pending?.takeIf { it.method in mutations }?.let { CodexReceipt(it.id,it.method) }
            store.save(CodexCheckpoint(node,e,project,thread,turn,active,uncertain,p))
            true
        } catch (_: Exception) {
            storageFailed = true; cards.clear(); renderCards()
            status.text = "Ошибка записи журнала. Изменения заблокированы; не повторяйте заявку."
            false
        }
    }

    private fun button(label: String, action: () -> Unit) {
        val b = Button(activity).apply { text = label; setOnClickListener { if (!busy) action() } }
        buttons.add(b); content.addView(b)
    }
    private fun present(d: AlertDialog) {
        if (!showing) return
        modal?.dismiss(); modal = d
        d.show(); d.window?.addFlags(WindowManager.LayoutParams.FLAG_SECURE)
    }
    private fun info(title: String, message: String) {
        present(AlertDialog.Builder(activity).setTitle(title).setMessage(message).setPositiveButton("Закрыть",null).create())
    }
    private fun choose(title: String, items: List<String>, selected: (String) -> Unit) {
        if (!showing || items.isEmpty()) { status.text = "Нет данных"; return }
        present(AlertDialog.Builder(activity).setTitle(title).setItems(items.toTypedArray()) { _, i ->
            if (authorized()) selected(items[i])
        }.setNegativeButton("Отмена",null).create())
    }
    private fun confirm(title: String, message: String, action: () -> Unit) {
        if (!showing || !authorized()) return
        present(AlertDialog.Builder(activity).setTitle(title).setMessage(message)
            .setPositiveButton("Подтвердить") { _, _ -> if (showing && authorized() && !busy) action() }
            .setNegativeButton("Отмена",null).create())
    }
    private fun sessions(page: String?) {
        val p = project ?: run { status.text = "Выберите проект"; return }
        request("sessions", JSONObject().put("project",p).apply { if (page != null) put("cursor",page) }) { r ->
            val a = r.getJSONArray("sessions")
            val rows = (0 until a.length()).map { a.getJSONObject(it) }
            val labels = rows.map { it.getString("id") + "\n" + it.optString("status","unknown") +
                " · " + it.optString("updated","—") + (if (it.optBoolean("managed")) " · ICC" else " · только чтение") }
            val next = r.optString("next","").takeIf { it.isNotEmpty() && it != "null" }
            choose("Сессии " + p, labels + if (next != null) listOf("Следующая страница") else emptyList()) { label ->
                val i = labels.indexOf(label)
                if (i < 0) { if (next != null) sessions(next); return@choose }
                val row = rows[i]
                if (!row.optBoolean("managed")) { info("Существующая сессия", "Только метаданные. Продолжение пока не поддерживается."); return@choose }
                if (active || uncertain || row.optString("status") != "idle") {
                    info("Сессия", "Для отправки нужен подтверждённый idle; активные/неизвестные задачи не перехватываются."); return@choose
                }
                thread = row.getString("id"); turn = null; caughtUp = false; cursor = 0; cards.clear(); renderCards()
                answer.text = "Сессия: " + thread + "\n"; if (persist()) status.text = "Сессия выбрана"
            }
        }
    }
    private fun clearModelSelection() {
        selectedModel = null; selectedEffort = null; selectionDeadline = 0
        modelLabel.text = "Модель и effort: текущие настройки Codex (без override)"
    }

    private fun models(page: String?) {
        val requestedAt = SystemClock.elapsedRealtime()
        request("models", JSONObject().apply { if (page != null) put("cursor",page) }) { r ->
            val a = r.getJSONArray("models")
            val rows = (0 until a.length()).map { a.getJSONObject(it) }
            val labels = rows.map { it.optString("name") + " · " + it.optString("model") }
            val next = r.optString("next","").takeIf { it.isNotEmpty() && it != "null" }
            choose("Модели из каталога Codex", labels + if (next != null) listOf("Следующая страница") else emptyList()) { label ->
                val i = labels.indexOf(label)
                if (i < 0) { if (next != null) models(next); return@choose }
                val entry = rows[i]
                val model = entry.optString("model")
                val efforts = entry.optJSONArray("efforts")
                if (!modelSelectionSupported || !enabled || !model.matches(Regex("[A-Za-z0-9_.:/-]{1,200}")) || efforts == null || efforts.length() == 0) {
                    info("Модель", "Только просмотр. Эта установка не подтвердила доступные уровни рассуждений."); return@choose
                }
                val levels = (0 until efforts.length()).map { efforts.getString(it) }.filter { it.matches(Regex("[A-Za-z0-9_-]{1,64}")) }
                choose("Уровень рассуждений · $model",levels) { effort ->
                    if (SystemClock.elapsedRealtime() - requestedAt >= 240000) {
                        status.text = "Каталог устарел; обновите список"; return@choose
                    }
                    selectedModel = model; selectedEffort = effort; selectionDeadline = requestedAt + 240000
                    modelLabel.text = "Следующее задание: $model · $effort"
                }
            }
        }
    }
    fun stopSessionNotices() {
        noticesEnabled = false; noticeGeneration++
        sessionAlerts.reset()
        noticeStatus.text = "Уведомления сеанса: выключены"
        IccSessionNotification.clear(activity)
    }

    private fun pollSessionNotices() {
        if (!showing || !noticesEnabled || busy || pending != null || !authorized()) return
        if (!IccSessionNotification.allowed(activity)) { stopSessionNotices(); return }
        val generation = noticeGeneration
        val n = node.ifEmpty { nodeInput.text.toString().trim() }
        val hasNode = n.matches(Regex("[A-Za-z0-9_-]{1,128}"))
        val id = UUID.randomUUID().toString()
        busy = true; buttons.forEach { it.isEnabled = false }
        Thread({
            val infra = runCatching {
                check(authorized())
                val (code,body) = IccOperatorKey.exchange(link,pc,null)
                check(code == 200)
                JSONObject(body)
            }.getOrNull()
            val codex = if (hasNode) runCatching {
                check(authorized())
                IccOperatorKey.codex(link,pc,n,null,id,"activity",JSONObject())
            }.getOrNull() else null
            handler.post {
                if (!showing) return@post
                busy = false; buttons.forEach { it.isEnabled = true }
                if (!noticesEnabled || generation != noticeGeneration || !authorized()) return@post
                noticeDue = SystemClock.elapsedRealtime() + 20_000
                val infrastructureCount = infra?.let { runCatching { sessionAlerts.infrastructure(it) }.getOrNull() }
                val codexCount = codex?.let { runCatching { sessionAlerts.codex(it,n,id) }.getOrNull() }
                noticeStatus.text = if (infrastructureCount == null || (hasNode && codexCount == null))
                    "Уведомления сеанса: часть источников недоступна"
                    else "Уведомления сеанса: последний опрос выполнен"
                val count = (infrastructureCount ?: 0) + (codexCount ?: 0)
                if (count > 0) runCatching { IccSessionNotification.post(activity,count) }
            }
        }, "icc-session-notices").start()
    }

    // Only signed reads; failures in one source do not hide another.
    private fun activityHistory(before: Long?, selectedNode: String? = null, combined: Boolean = false) {
        if (!showing || busy || !authorized()) return
        val n = selectedNode ?: node.ifEmpty { nodeInput.text.toString().trim() }
        val hasNode = n.matches(Regex("[A-Za-z0-9_-]{1,128}"))
        if (!hasNode && !combined) {
            status.text = "Укажите корректный ID узла"; return
        }
        val id = UUID.randomUUID().toString()
        val params = JSONObject().apply { if (before != null) put("before",before) }
        busy = true; buttons.forEach { it.isEnabled = false }
        Thread({
            val sources = mutableListOf<IccEventCenter.Source>()
            if (combined && before == null) {
                val infra = runCatching {
                    check(authorized())
                    val (code, body) = IccOperatorKey.exchange(link,pc,null)
                    check(code == 200)
                    IccEventCenter.infrastructure(JSONObject(body))
                }.getOrNull()
                sources.add(infra ?: IccEventCenter.Source(listOf("Инфраструктура: события недоступны"),emptyList()))
            }
            val codex = if (hasNode) runCatching {
                check(authorized())
                IccEventCenter.codex(IccOperatorKey.codex(link,pc,n,null,id,"activity",params),n,id,before)
            }.getOrNull() else null
            sources.add(codex ?: IccEventCenter.Source(listOf(if (hasNode)
                "Codex: история недоступна" else "Codex: укажите ID узла"),emptyList()))
            val message = IccEventCenter.render(sources)
            handler.post {
                if (!showing) return@post
                busy = false; buttons.forEach { it.isEnabled = true }
                if (!authorized()) { status.text = "Войдите как оператор"; return@post }
                val dialog = AlertDialog.Builder(activity)
                    .setTitle(if (combined && before == null) "ICC · Центр событий" else "ICC · История Codex")
                    .setMessage(message).setNegativeButton("Закрыть",null)
                codex?.next?.let { cursor ->
                    dialog.setPositiveButton("Ранее Codex") { _, _ ->
                        if (showing && authorized()) activityHistory(cursor,n,false)
                    }
                }
                present(dialog.create())
            }
        }, "icc-event-center").start()
    }

    private fun request(method: String, params: JSONObject = JSONObject(), success: (JSONObject) -> Unit) {
        if (storageFailed || busy || pending != null || !authorized() || node.isEmpty() || (method != "connection" && (!ready || epoch == null)) ||
            (method in mutations && (!enabled || !caughtUp || uncertain))) {
            status.text = "Войдите, подключитесь или проверьте предыдущую заявку"; return
        }
        val job = Pending(UUID.randomUUID().toString(),method,success)
        pending = job
        if (method in mutations && !persist()) return
        val n = node; val e = if (method == "connection") null else epoch
        runJob(job) { IccOperatorKey.codex(link,pc,n,e,job.id,method,params) }
    }
    private fun recover() {
        val job = pending ?: run { status.text = "Нет ожидающей заявки"; return }
        if (storageFailed || busy || !authorized()) return
        val n = node
        runJob(job) { IccOperatorKey.codex(link,pc,n,null,UUID.randomUUID().toString(),"result",JSONObject().put("job",job.id)) }
    }
    private fun runJob(job: Pending, initial: () -> JSONObject) {
        busy = true; buttons.forEach { it.isEnabled = false }
        if (job.method != "events") status.text = "Запрос: " + job.method + "\n" + job.id
        val n = node
        Thread({
            var result: JSONObject? = null
            try {
                check(authorized())
                var record = initial()
                val end = SystemClock.elapsedRealtime() + 25_000
                while (record.optString("state") in setOf("queued","running") && SystemClock.elapsedRealtime() < end) {
                    Thread.sleep(600)
                    check(authorized())
                    record = IccOperatorKey.codex(link,pc,n,null,UUID.randomUUID().toString(),"result",JSONObject().put("job",job.id))
                }
                result = record
            } catch (_: Exception) { /* Never retry submit or disclose payload in logs. */ }
            handler.post {
                if (!showing) return@post
                busy = false; buttons.forEach { it.isEnabled = true }
                val r = result
                if (r == null || r.optString("state") in setOf("queued","running")) {
                    status.text = "Исход пока неизвестен. ID " + job.id + ". Проверьте результат без повторной отправки."
                    cards.clear(); renderCards()
                    return@post
                }
                if (r.optString("id") != job.id || r.optString("node") != n || r.optString("method") != job.method) {
                    status.text = "Несовпадение идентификатора результата"; cards.clear(); renderCards(); return@post
                }
                if (!authorized()) { cards.clear(); renderCards(); status.text = "Сессия оператора закрыта. Войдите и проверьте исход заявки."; return@post }
                pending = null
                if (r.optString("state") == "succeeded" && r.optBoolean("result_available") && r.optJSONObject("result") != null) {
                    try { job.success(r.getJSONObject("result")) } catch (_: Exception) {
                        status.text = "Ответ не соответствует контракту"; uncertain = true
                    }
                } else {
                    status.text = "Заявка " + job.id + ": " + r.optString("state","unknown") + " · " + r.optString("error","нет результата")
                    if (job.method in mutations) uncertain = true
                }
                if (job.method in mutations) persist()
            }
        }, "icc-codex-request").start()
    }
    private fun events() {
        if (!ready || epoch == null || !authorized() || busy || pending != null || storageFailed) return
        request("events", JSONObject().put("after",cursor)) { r ->
            if (r.getString("epoch") != epoch) { uncertain = true; ready = false; caughtUp = false; cards.clear(); renderCards(); persist(); status.text = "Эпоха изменилась; переподключитесь"; return@request }
            if (r.optBoolean("gap") || !r.optBoolean("connected")) {
                uncertain = true; cards.clear(); append("\n[Разрыв событий или недоступный Codex; состояние неизвестно]\n")
            }
            val a = r.getJSONArray("events")
            for (i in 0 until a.length()) {
                val e = a.getJSONObject(i)
                when (e.optString("kind")) {
                    "approval" -> if (!uncertain && active && e.optString("thread") == thread && e.optString("turn") == turn) cards[e.getString("approval")] = e
                    "approval-expired","approval-answered","approval-resolved" -> cards.remove(e.optString("approval"))
                    // A replay of old events must not select an unrelated or previous turn.
                    "turn/started" -> Unit
                    "turn/completed" -> if (e.optString("thread") == thread && e.optString("turn") == turn) {
                        active = false; cards.clear(); append("\n[" + e.optString("status","unknown") + "]\n")
                    }
                    "item/agentMessage/delta" -> if (e.optString("thread") == thread && e.optString("turn") == turn) append(e.optString("text"))
                    "event-omitted" -> { uncertain = true; cards.clear() }
                }
            }
            cursor = r.getLong("cursor")
            caughtUp = cursor == r.getLong("latest") && r.optBoolean("connected") && !r.optBoolean("gap")
            if (!persist()) return@request
            renderCards()
            status.text = "Узел: " + node + " · проект: " + (project ?: "—") + " · " +
                (if (uncertain) "состояние неизвестно" else if (active) "в работе" else "связь установлена") +
                "\nОбновлено: " + java.util.Date()
        }
    }
    private fun append(text: String) {
        val s = answer.text.toString() + text
        answer.text = if (s.length <= 65536) s else "[Ранние события не отображаются]\n" + s.takeLast(60000)
    }
    private fun renderCards() {
        approvals.removeAllViews()
        if (!caughtUp || !active || uncertain || storageFailed) return
        for ((id,card) in cards) {
            val b = Button(activity).apply {
                text = "Подтверждение · " + id
                setOnClickListener { approval(card) }
            }
            approvals.addView(b)
        }
    }
    private fun approval(card: JSONObject) {
        if (!authorized() || busy || uncertain || !enabled || !ready || !caughtUp || storageFailed) return
        val hash = runCatching { CodexCard.hash(card) }.getOrNull() ?: return
        val message = "Узел: " + node + "\n" + CodexCard.fields.joinToString("\n\n") { k ->
            k + ": " + (if (card.isNull(k)) "—" else card.get(k).toString())
        }
        val builder = AlertDialog.Builder(activity).setTitle("Разрешение Codex (однократно)").setMessage(message)
            .setNegativeButton("Запретить") { _, _ -> decision(card,hash,"decline") }
            .setNeutralButton("Закрыть",null)
        if (CodexCard.acceptable(card)) builder.setPositiveButton("Разрешить один раз") { _, _ -> decision(card,hash,"accept") }
        present(builder.create())
    }
    private fun decision(card: JSONObject, hash: String, value: String) {
        val id = card.getString("approval")
        if (!authorized() || busy || uncertain || !ready || !caughtUp || storageFailed || cards[id] !== card || (value == "accept" && !CodexCard.acceptable(card))) return
        val p = JSONObject()
        for (k in listOf("approval","thread","turn","item")) p.put(k,card.getString(k))
        p.put("decision",value).put("card_hash",hash)
        request("decision",p) { cards.remove(id); renderCards(); status.text = "Решение принято; итог команды ещё не подтверждён." }
    }
}
