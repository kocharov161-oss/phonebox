package net.oxog.phonebox.deskpanel

import org.json.JSONArray
import org.json.JSONObject
import java.util.Date

/** Read-only projection. No operation, approval, prompt or raw result can be executed here. */
internal object IccEventCenter {
    data class Entry(val at: Double, val label: String)
    data class Source(val notes: List<String>, val entries: List<Entry>, val next: Long? = null)

    private val id = Regex("[A-Za-z0-9_-]{1,128}")
    private val checks = Regex("[A-Za-z0-9_.:/@-]{1,128}")
    private val states = mapOf(
        "ok" to "доступен", "unreachable" to "недоступен", "http-error" to "ошибка HTTP",
        "auth" to "ошибка авторизации", "identity" to "ошибка идентичности", "timeout" to "тайм-аут",
        "missing" to "нет данных", "stale" to "данные устарели", "pending" to "ожидание",
        "inactive" to "служба остановлена", "unreadable-or-empty" to "хранилище недоступно или пусто",
        "overdue" to "просрочено", "warning" to "предупреждение", "unknown" to "неизвестно",
        "queued" to "в очереди", "running" to "выполняется", "awaiting-confirmation" to "ожидает подтверждения",
        "awaiting-approval" to "ожидает допуска", "succeeded" to "успешно", "failed" to "ошибка",
        "interrupted" to "прервано", "expired" to "просрочено", "issued" to "выдано",
        "inProgress" to "в работе", "completed" to "завершено", "requested" to "ожидает решения",
        "accept" to "разрешено", "decline" to "отклонено", "resolved" to "закрыто",
        "disconnected" to "нет связи", "omitted" to "пропущено")
    private val kinds = mapOf(
        "created" to "создана", "snapshot" to "снимок старой заявки", "transition" to "смена состояния",
        "confirmed" to "подтверждено на устройстве", "approved" to "допуск владельца",
        "turn/started" to "запуск задачи", "turn/completed" to "завершение задачи",
        "approval" to "запрос подтверждения", "approval-answered" to "ответ на подтверждение",
        "approval-expired" to "подтверждение просрочено", "approval-resolved" to "подтверждение закрыто",
        "disconnected" to "разрыв связи", "event-omitted" to "пропуск события")
    private fun state(value: String) = states[value] ?: "неизвестно"
    private fun identifier(value: String): String = value.also { require(id.matches(it)) }
    private fun checkName(value: String): String = value.takeIf { checks.matches(it) } ?: "проверка"
    private fun time(obj: JSONObject): Double {
        val n = obj.get("at") as? Number ?: error("invalid timestamp")
        return n.toDouble().also { require(it.isFinite() && it > 0 && it < 253402300800.0) }
    }
    private fun seq(obj: JSONObject, field: String): Long {
        val n = obj.get(field)
        require(n is Int || n is Long)
        return (n as Number).toLong().also { require(it in 1..9007199254740991L) }
    }
    private fun rows(array: JSONArray, max: Int): List<JSONObject> {
        require(array.length() <= max)
        return (0 until array.length()).map { array.getJSONObject(it) }
    }

    fun infrastructure(reply: JSONObject): Source {
        val center = reply.getJSONObject("event_center")
        require(center.getInt("schema") == 1)
        val notes = mutableListOf<String>()
        val monitor = center.getJSONObject("monitor")
        val fresh = monitor.getString("state") == "fresh"
        notes.add(if (fresh) "Мониторинг: актуален" else "Мониторинг: состояние неизвестно / данные недоступны")
        val alerts = rows(center.getJSONArray("alerts"),32)
        val total = center.getInt("alerts_total")
        require(total >= alerts.size)
        if (fresh) {
            notes.add("Предупреждения: " + total)
            for (a in alerts) {
                val target = identifier(a.getString("target"))
                notes.add(target + " · " + checkName(a.getString("check")) + " · " + state(a.getString("state")))
            }
            if (total > alerts.size) notes.add("Показаны не все предупреждения.")
        }
        val maintenance = center.optJSONObject("maintenance")
        if (maintenance != null) {
            val scheduled = maintenance.optJSONObject("scheduled")
            notes.add(when (maintenance.optString("state")) {
                "fresh" -> "Плановые проверки: данные получены"
                "partial" -> "Плановые проверки: неполные данные"
                "not-configured" -> "Плановые проверки: не настроены"
                else -> "Плановые проверки: недоступны"
            })
            if (fresh && scheduled != null && maintenance.optString("state") in setOf("fresh","partial")) {
                for (c in rows(scheduled.getJSONArray("checks"),32)) {
                    if (c.getString("state") == "ok") continue
                    val value = c.opt("value") as? Number
                    val metric = if (value != null && value.toDouble().isFinite()) " · " + value.toString() else ""
                    notes.add(identifier(c.getString("target")) + " · " + checkName(c.getString("kind")) +
                        " · " + state(c.getString("state")) + metric)
                }
            }
        } else notes.add("Плановые проверки: API не поддерживается")
        val audit = reply.optJSONObject("audit")
        if (audit == null) {
            notes.add("Долговременный аудит: API не поддерживается")
            return Source(notes, emptyList())
        }
        require(audit.getInt("schema") == 1)
        val archive = audit.getJSONObject("monitor")
        notes.add(if (archive.getString("state") == "available") "История доступности: получена" else "История доступности: недоступна")
        val entries = rows(audit.getJSONArray("items"),48).map { e ->
            val target = identifier(e.getString("target"))
            val label = when (e.getString("source")) {
                "monitor" -> "Мониторинг · " + target + " · " + state(e.getString("state"))
                "operation" -> "Операция · " + target + " · " + checkName(e.getString("check")) + " · " +
                    (kinds[e.optString("kind")] ?: "состояние") + " · " + state(e.getString("state"))
                else -> error("unknown audit source")
            }
            Entry(time(e),label)
        }
        if (!audit.getJSONObject("operation").isNull("next_before") || !archive.isNull("next_before"))
            notes.add("Показана последняя страница аудита; более ранние записи пока доступны только серверу.")
        return Source(notes,entries)
    }

    fun codex(receipt: JSONObject, node: String, requestId: String, before: Long?): Source {
        require(receipt.getString("id") == requestId && receipt.getString("node") == node &&
            receipt.getString("method") == "activity" && receipt.getString("state") == "succeeded" &&
            receipt.getBoolean("result_available"))
        val archive = receipt.getJSONObject("result")
        require(archive.getInt("schema") == 1 && archive.getString("target") == node)
        val notes = mutableListOf("Codex · " + identifier(node), "Время событий Codex — время наблюдения.")
        val bg = archive.optJSONObject("background")
        val feed = bg?.optJSONObject("value")
        notes.add(when {
            bg == null || feed == null -> "Фоновый сбор: нет данных"
            !bg.optBoolean("fresh") -> "Фоновый сбор: данные устарели"
            !feed.optBoolean("connected") -> "Фоновый сбор: соединение прервано"
            else -> "Фоновый сбор: актуальные данные"
        })
        if (feed?.optBoolean("gap") == true || archive.optJSONObject("app_server")?.optJSONObject("value")?.optBoolean("gap") == true)
            notes.add("В истории возможны пропуски.")
        notes.add(if (archive.optJSONObject("worker")?.optString("state") == "online") "Worker: доступен" else "Worker: состояние неизвестно")
        val limits = archive.optJSONObject("limits")
        var observed = false
        if (limits != null && limits.optBoolean("fresh")) {
            for (name in listOf("primary","secondary")) {
                val value = limits.optJSONObject("value")?.optJSONObject(name)?.opt("usedPercent") as? Number
                if (value != null && value.toDouble().isFinite() && value.toDouble() in 0.0..100.0) {
                    notes.add((if (name == "primary") "Основной лимит: " else "Дополнительный лимит: ") + value.toString() + "% использовано")
                    observed = true
                }
            }
        }
        if (!observed) notes.add("Лимиты: нет актуального наблюдения")
        var previous = before ?: Long.MAX_VALUE
        val entries = rows(archive.getJSONArray("events"),24).map { e ->
            require(e.getString("source") == "codex" && e.getString("target") == node && e.getString("time_basis") == "observed")
            val current = seq(e,"seq")
            require(current < previous); previous = current
            Entry(time(e),"Codex · " + node + " · " + (kinds[e.optString("kind")] ?: "событие") +
                " · " + state(e.getString("state")))
        }.toMutableList()
        val next = if (archive.isNull("next_before")) null else seq(archive,"next_before")
        require(next == null || (entries.isNotEmpty() && next == previous))
        // Receipts describe acceptance/execution of a request, never turn completion.
        // They are a latest snapshot, not part of an older paginated event page.
        if (before == null) for (r in rows(archive.getJSONArray("receipts"),24)) {
            require(r.getString("source") == "codex" && r.getString("target") == node &&
                r.getString("kind") == "request-receipt" && r.getString("time_basis") in setOf("created","finished"))
            entries.add(Entry(time(r),"Codex · " + node + " · квитанция запроса " + checkName(r.getString("check")) +
                " · " + state(r.getString("state"))))
        }
        return Source(notes,entries,next)
    }

    fun render(sources: List<Source>): String {
        val entries = sources.flatMap { it.entries }.sortedByDescending { it.at }
        return (sources.flatMap { it.notes } + listOf("", "Хронология") +
            if (entries.isEmpty()) listOf("Нет полученных записей на этой странице.")
            else entries.map { Date((it.at * 1000).toLong()).toString() + " · " + it.label }).joinToString("\n")
    }
}
