from datetime import datetime, time, timedelta

from app import MOSCOW, STATUSES, create_ticket, event, today, write


CLIENTS = (
    "Ателье «Линия Севера»", "Мастерская «Тёплый шрифт»", "Студия «Бумажный кит»",
    "Книжная «Листок 18»", "Кафе «Янтарное зерно»", "Бюро «Контур 18»",
    "Центр «Вектор Юг»", "Магазин «Окно в сад»",
)
ASSIGNEES = ("Алина Маякова", "Кирилл Озернин", "Михаил Берестов")
# Тема, статус, приоритет, исполнитель (индекс), смещение срока относительно дня загрузки.
TICKETS = (
    ("Не открывается общий каталог", "active", "high", 0, -1),
    ("Подготовить рабочее место для нового менеджера", "new", "normal", 1, 3),
    ("Проверить настройки резервного копирования", "active", "normal", 2, 0),
    ("Восстановить доступ к учебному порталу", "done", "high", 0, -3),
    ("Настроить печать накладных", "new", "low", None, None),
    ("Заменить кабель в переговорной", "done", "low", 1, -2),
    ("Обновить шаблон ведомости", "cancelled", "normal", 2, -4),
    ("Подключить сканер документов", "active", "normal", 1, 1),
    ("Импортировать контакты из таблицы", "new", "normal", 2, 4),
    ("Проверить выгрузку отчёта", "done", "normal", 0, -2),
    ("Настроить проектор для презентации", "active", "high", 1, -2),
    ("Исправить подписи в форме заказа", "done", "low", 2, 1),
    ("Открыть доступ к папке с макетами", "new", "high", 0, 0),
    ("Проверить рабочее место кассира", "active", "normal", 2, 2),
    ("Подготовить памятку по архивированию", "new", "low", None, None),
    ("Восстановить ярлыки на рабочем столе", "done", "normal", 0, -5),
    ("Сменить раскладку этикетки", "cancelled", "low", None, None),
    ("Обновить права для отдела закупок", "done", "high", 1, -1),
    ("Проверить подключение в учебном зале", "active", "high", 2, 1),
    ("Настроить шаблон еженедельной сводки", "new", "normal", 0, 5),
)


def seed():
    base = today()
    with write() as connection:
        marker = connection.execute("INSERT OR IGNORE INTO demo_batches VALUES (?)", ("course-18",))
        if not marker.rowcount:
            return False
        clients = [
            connection.execute(
                "INSERT INTO clients (name, contact) VALUES (?, ?)",
                (f"{name} · учебный клиент", f"client{index}@example.invalid"),
            ).lastrowid for index, name in enumerate(CLIENTS, 1)
        ]
        assignees = [
            connection.execute("INSERT INTO assignees (name) VALUES (?)", (f"{name} · учебный",)).lastrowid
            for name in ASSIGNEES
        ]
        for index, (subject, status, priority, assignee, offset) in enumerate(TICKETS):
            created = base - timedelta(days=7 + index % 4)
            due = (base + timedelta(days=offset)).isoformat() if offset is not None else None
            started = datetime.combine(created, time(10), MOSCOW).isoformat()
            ticket_id = create_ticket(
                connection, clients[index % len(clients)], f"{subject} · учебная",
                f"Учебная заявка. Просьба выполнить работу: {subject.lower()}.",
                created.isoformat(), priority, assignees[assignee] if assignee is not None else None, due, started,
            )
            result = completed = None
            if status in ("active", "done"):
                event(connection, ticket_id, "status", "Новая → В работе. Учебная обработка.",
                      datetime.combine(created + timedelta(days=1), time(11), MOSCOW).isoformat())
            if status == "done":
                finished = min(base - timedelta(days=1), base + timedelta(days=offset))
                completed = finished.isoformat()
                result = f"Учебный результат: работа «{subject}» выполнена, итог проверен."
                event(connection, ticket_id, "status", f"В работе → Выполнена.\nДата завершения: {completed}. {result}",
                      datetime.combine(finished, time(15), MOSCOW).isoformat())
            if status == "cancelled":
                event(connection, ticket_id, "status", f"Новая → {STATUSES[status]}. Учебная отмена.",
                      datetime.combine(created + timedelta(days=1), time(14), MOSCOW).isoformat())
            connection.execute(
                "UPDATE tickets SET status = ?, result = ?, completed_on = ? WHERE id = ?",
                (status, result, completed, ticket_id),
            )
    return True
