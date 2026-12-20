import csv
import hmac
import io
import os
import secrets
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from flask import (
    Flask, Response, abort, flash, g, redirect, render_template, request, session, url_for,
)


MOSCOW = ZoneInfo("Europe/Moscow")
STATUSES = {"new": "Новая", "active": "В работе", "done": "Выполнена", "cancelled": "Отменена"}
PRIORITIES = {"high": "Высокий", "normal": "Обычный", "low": "Низкий"}
TRANSITIONS = {
    "new": {"active": "Взять в работу", "cancelled": "Отменить заявку"},
    "active": {"done": "Завершить заявку", "cancelled": "Отменить заявку"},
    "done": {"active": "Переоткрыть заявку"},
    "cancelled": {},
}
EVENTS = {
    "created": "Создана заявка", "priority": "Изменён приоритет", "assignment": "Изменено назначение",
    "status": "Изменён статус", "reopened": "Заявка переоткрыта",
}
TICKET_QUERY = """
    SELECT t.*, c.name AS client, c.contact, a.name AS assignee,
        (t.due_on IS NOT NULL AND t.due_on < :today AND t.status IN ('new', 'active')) AS overdue
    FROM tickets t JOIN clients c ON c.id = t.client_id
    LEFT JOIN assignees a ON a.id = t.assignee_id
"""


def today():
    return datetime.now(MOSCOW).date()


def db():
    if "db" not in g:
        g.db = sqlite3.connect(g.app_database, timeout=10)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


@contextmanager
def write():
    connection = db()
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        yield connection


def event(connection, ticket_id, kind, comment, occurred_at=None):
    stamp = occurred_at or datetime.now(timezone.utc).isoformat(timespec="seconds")
    connection.execute(
        "INSERT INTO events (ticket_id, occurred_at, kind, comment) VALUES (?, ?, ?, ?)",
        (ticket_id, stamp, kind, comment),
    )


def create_ticket(connection, client_id, subject, description, created, priority, assignee, due, stamp=None):
    # Writers take an immediate transaction; the sequence cannot change between these statements.
    row = connection.execute("SELECT seq FROM sqlite_sequence WHERE name = ?", ("tickets",)).fetchone()
    number = f"З-{(row['seq'] if row else 0) + 1:04d}"
    ticket_id = connection.execute(
        """INSERT INTO tickets (number, client_id, subject, description, created_on, priority, assignee_id, due_on)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (number, client_id, subject, description, created, priority, assignee, due),
    ).lastrowid
    event(connection, ticket_id, "created", f"{number} · {subject}", stamp)
    return ticket_id


def iso_date(value, field, errors, required=False):
    if not value:
        if required:
            errors[field] = "Укажите дату."
        return None
    try:
        parsed = date.fromisoformat(value)
        if parsed.isoformat() == value:
            return value
    except ValueError:
        pass
    errors[field] = "Введите корректную дату в формате ГГГГ-ММ-ДД."
    return None


def text_field(form, field, errors, limit, required=True):
    value = form.get(field, "").strip()
    if not value and required:
        errors[field] = "Заполните это поле."
    elif len(value) > limit:
        errors[field] = f"Допустимо не более {limit} символов."
    return value


def find_choice(connection, query, value):
    if not value.isascii() or not value.isdecimal() or len(value) > 18:
        return None
    return connection.execute(query, (int(value),)).fetchone()


def assignment(connection, form, errors, current_id=None, required=False):
    value = form.get("assignee_id", "")
    selected = None
    if value:
        selected = find_choice(connection, "SELECT * FROM assignees WHERE id = ?", value)
        if not selected or (not selected["active"] and selected["id"] != current_id):
            errors["assignee_id"] = "Выберите действующего исполнителя."
    elif required:
        errors["assignee_id"] = "Назначьте исполнителя."
    return (selected["id"] if selected else None), iso_date(
        form.get("due_on", ""), "due_on", errors, required
    )


def list_assignees(connection, active_only=False):
    return connection.execute(
        "SELECT * FROM assignees WHERE (? = 0 OR active = 1) ORDER BY active DESC, name, id",
        (int(active_only),),
    ).fetchall()


def ticket(connection, ticket_id):
    return connection.execute(
        TICKET_QUERY + " WHERE t.id = :id", {"id": ticket_id, "today": today().isoformat()}
    ).fetchone()


def filtered_tickets(connection, args):
    params = {"today": today().isoformat()}
    conditions = []
    errors = {}
    if args.get("status"):
        if args["status"] in STATUSES:
            conditions.append("t.status = :status")
            params["status"] = args["status"]
        else:
            errors["status"] = "Выберите статус из списка."
    if args.get("assignee_id"):
        assignee = find_choice(connection, "SELECT * FROM assignees WHERE id = ?", args["assignee_id"])
        if assignee:
            conditions.append("t.assignee_id = :assignee")
            params["assignee"] = assignee["id"]
        else:
            errors["assignee_id"] = "Выберите исполнителя из списка."
    start = iso_date(args.get("due_from", ""), "due_from", errors)
    end = iso_date(args.get("due_to", ""), "due_to", errors)
    if start and end and start > end:
        errors["due_to"] = "Конечный срок не может быть раньше начала периода."
    if start:
        conditions.append("t.due_on >= :start")
        params["start"] = start
    if end:
        conditions.append("t.due_on <= :end")
        params["end"] = end
    if args.get("overdue") == "1":
        conditions.append("t.due_on < :today AND t.status IN ('new', 'active')")
    if errors:
        return [], errors
    where = (" WHERE " + " AND ".join(conditions)) if conditions else ""
    order = """ ORDER BY CASE t.priority WHEN 'high' THEN 0 WHEN 'normal' THEN 1 ELSE 2 END,
        t.due_on IS NULL, t.due_on, t.id DESC"""
    return connection.execute(TICKET_QUERY + where + order, params).fetchall(), errors


def statistics(connection):
    row = connection.execute(
        """SELECT count(*) AS total,
           count(CASE WHEN status = 'new' THEN 1 END) AS new,
           count(CASE WHEN status = 'active' THEN 1 END) AS active,
           count(CASE WHEN status = 'done' THEN 1 END) AS done,
           count(CASE WHEN status = 'cancelled' THEN 1 END) AS cancelled,
           count(CASE WHEN due_on < ? AND status IN ('new', 'active') THEN 1 END) AS overdue
           FROM tickets""",
        (today().isoformat(),),
    ).fetchone()
    return dict(row)


def csv_cell(value):
    text = "" if value is None else str(value)
    if text.lstrip().startswith(("=", "+", "-", "@", "＝", "＋", "－", "＠")) or text.startswith(("\t", "\r", "\n")):
        return "'" + text
    return text


def create_app(config=None):
    app = Flask(__name__, instance_path=str(Path(__file__).resolve().parent / "instance"))
    app.config.from_mapping(
        SECRET_KEY=os.environ.get("SECRET_KEY"),
        DATABASE=Path(app.instance_path) / "tickets.sqlite3",
        SESSION_COOKIE_NAME="tochka_kontrolya",
        SESSION_COOKIE_SAMESITE="Lax",
        MAX_CONTENT_LENGTH=64 * 1024,
    )
    if config:
        app.config.update(config)
    if not app.secret_key:
        raise RuntimeError("Задайте секрет SECRET_KEY в окружении. См. README.md.")

    @app.before_request
    def prepare_request():
        g.app_database = app.config["DATABASE"]
        if request.method == "POST":
            expected = session.get("csrf_token", "")
            supplied = request.form.get("csrf_token", "")
            if not expected or not hmac.compare_digest(expected.encode(), supplied.encode()):
                abort(400, description="Форма устарела. Откройте страницу заново и повторите действие.")

    @app.teardown_appcontext
    def close_database(_error):
        connection = g.pop("db", None)
        if connection is not None:
            connection.close()

    @app.context_processor
    def globals_for_templates():
        if "csrf_token" not in session:
            session["csrf_token"] = secrets.token_urlsafe(32)
        return dict(statuses=STATUSES, priorities=PRIORITIES, csrf_token=session["csrf_token"], today=today())

    @app.template_filter("ru_date")
    def ru_date(value):
        return date.fromisoformat(value).strftime("%d.%m.%Y") if value else "—"

    @app.template_filter("moscow_time")
    def moscow_time(value):
        return datetime.fromisoformat(value).astimezone(MOSCOW).strftime("%d.%m.%Y в %H:%M")

    @app.errorhandler(400)
    @app.errorhandler(404)
    @app.errorhandler(413)
    def error_page(error):
        messages = {404: "Страница или запись не найдена.", 413: "Данные формы слишком велики."}
        return render_template("error.html", message=messages.get(error.code, error.description)), error.code

    @app.get("/")
    def journal():
        rows, errors = filtered_tickets(db(), request.args)
        return render_template(
            "journal.html", rows=rows, errors=errors, filters=request.args,
            export_filters={key: request.args[key] for key in ("status", "assignee_id", "due_from", "due_to", "overdue")
                            if request.args.get(key)},
            assignees=list_assignees(db()), stats=statistics(db()),
        ), 422 if errors else 200

    @app.get("/tickets/export")
    def export():
        rows, errors = filtered_tickets(db(), request.args)
        if errors:
            return render_template(
                "journal.html", rows=rows, errors=errors, filters=request.args,
                assignees=list_assignees(db()), stats=statistics(db()),
            ), 422
        output = io.StringIO(newline="")
        writer = csv.writer(output, delimiter=";")
        writer.writerow(("Номер", "Клиент", "Контакт", "Тема", "Описание", "Дата", "Приоритет",
                         "Исполнитель", "Срок", "Статус", "Просрочена", "Результат", "Дата завершения"))
        for row in rows:
            values = (
                row["number"], row["client"], row["contact"], row["subject"], row["description"],
                row["created_on"], PRIORITIES[row["priority"]], row["assignee"], row["due_on"],
                STATUSES[row["status"]], "Да" if row["overdue"] else "Нет", row["result"], row["completed_on"],
            )
            writer.writerow(csv_cell(value) for value in values)
        return Response(
            "\ufeff" + output.getvalue(), content_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="tickets.csv"'},
        )

    @app.route("/tickets/new", methods=["GET", "POST"])
    def new_ticket():
        connection = db()
        form = request.form if request.method == "POST" else {"priority": "normal", "created_on": today().isoformat()}
        errors = {}
        if request.method == "POST":
            with write() as connection:
                subject = text_field(form, "subject", errors, 160)
                description = text_field(form, "description", errors, 4000)
                created = iso_date(form.get("created_on", ""), "created_on", errors, required=True)
                priority = form.get("priority")
                if priority not in PRIORITIES:
                    errors["priority"] = "Выберите приоритет."
                assignee_id, due = assignment(connection, form, errors)
                client_id = None
                if form.get("client_id", "new") == "new":
                    name = text_field(form, "client_name", errors, 120)
                    contact = text_field(form, "contact", errors, 200)
                else:
                    client = find_choice(connection, "SELECT id FROM clients WHERE id = ?", form["client_id"])
                    if client:
                        client_id = client["id"]
                    else:
                        errors["client_id"] = "Выберите клиента из списка."
                if not errors:
                    if client_id is None:
                        client_id = connection.execute(
                            "INSERT INTO clients (name, contact) VALUES (?, ?)", (name, contact)
                        ).lastrowid
                    ticket_id = create_ticket(connection, client_id, subject, description, created, priority, assignee_id, due)
            if not errors:
                flash("Заявка зарегистрирована.", "success")
                return redirect(url_for("detail", ticket_id=ticket_id), 303)
        return render_template(
            "new.html", form=form, errors=errors, assignees=list_assignees(connection, active_only=True),
            clients=connection.execute("SELECT * FROM clients ORDER BY name, id").fetchall(),
        ), 422 if errors else 200

    def detail_page(ticket_id, errors=None, panel=None, form=None, status=200):
        connection = db()
        row = ticket(connection, ticket_id)
        if row is None:
            abort(404)
        history = connection.execute(
            "SELECT * FROM events WHERE ticket_id = ? ORDER BY id DESC", (ticket_id,)
        ).fetchall()
        return render_template(
            "detail.html", row=row, history=history, event_names=EVENTS,
            assignees=list_assignees(connection), transitions=TRANSITIONS[row["status"]],
            errors=errors or {}, panel=panel, form=form or {},
        ), status

    @app.get("/tickets/<int:ticket_id>")
    def detail(ticket_id):
        return detail_page(ticket_id)

    @app.post("/tickets/<int:ticket_id>/<any(plan, transition):panel>")
    def update(ticket_id, panel):
        form = request.form
        errors = {}
        with write() as connection:
            row = ticket(connection, ticket_id)
            if row is None:
                abort(404)
            if form.get("revision") != str(row["revision"]):
                return detail_page(
                    ticket_id, {"general": "Карточка уже изменилась. Проверьте текущие данные и повторите действие."},
                    panel, status=409,
                )
            if panel == "plan":
                update_plan(connection, row, form, errors)
            else:
                change_status(connection, row, form, errors)
        if errors:
            return detail_page(ticket_id, errors, panel, form, 422)
        flash("Изменения сохранены.", "success")
        return redirect(url_for("detail", ticket_id=ticket_id), 303)

    @app.route("/assignees", methods=["GET", "POST"])
    def assignees():
        errors = {}
        name = ""
        if request.method == "POST":
            name = text_field(request.form, "name", errors, 120)
            if not errors:
                with write() as connection:
                    connection.execute("INSERT INTO assignees (name, active) VALUES (?, 1)", (name,))
                flash("Исполнитель добавлен.", "success")
                return redirect(url_for("assignees"), 303)
        return render_template(
            "assignees.html", assignees=list_assignees(db()), name=name, errors=errors,
        ), 422 if errors else 200

    @app.post("/assignees/<int:assignee_id>/activity")
    def assignee_activity(assignee_id):
        active = request.form.get("active")
        if active not in ("0", "1"):
            abort(400, description="Укажите корректную активность исполнителя.")
        with write() as connection:
            cursor = connection.execute("UPDATE assignees SET active = ? WHERE id = ?", (int(active), assignee_id))
            if not cursor.rowcount:
                abort(404)
        flash("Активность исполнителя обновлена.", "success")
        return redirect(url_for("assignees"), 303)

    @app.get("/summary")
    def summary():
        return render_template("summary.html", stats=statistics(db()))

    @app.cli.command("seed-demo")
    def seed_demo():
        from demo import seed

        g.app_database = app.config["DATABASE"]
        print("Учебные данные добавлены." if seed() else "Учебные данные уже были добавлены.")

    Path(app.config["DATABASE"]).parent.mkdir(parents=True, exist_ok=True)
    with app.app_context():
        g.app_database = app.config["DATABASE"]
        db().executescript(Path(app.root_path, "schema.sql").read_text(encoding="utf-8"))
    return app


def update_plan(connection, row, form, errors):
    priority = form.get("priority")
    if priority not in PRIORITIES:
        errors["priority"] = "Выберите приоритет."
    editable = row["status"] in ("new", "active")
    assignee_id, due = row["assignee_id"], row["due_on"]
    if editable:
        assignee_id, due = assignment(connection, form, errors, assignee_id, required=row["status"] == "active")
    if errors:
        return
    changes = []
    if priority != row["priority"]:
        changes.append(("priority", f"{PRIORITIES[row['priority']]} → {PRIORITIES[priority]}"))
    if (assignee_id, due) != (row["assignee_id"], row["due_on"]):
        assignee = connection.execute("SELECT name FROM assignees WHERE id = ?", (assignee_id,)).fetchone()
        changes.append((
            "assignment", f"Исполнитель: {row['assignee'] or '—'} → {assignee['name'] if assignee else '—'}; "
            f"срок: {row['due_on'] or '—'} → {due or '—'}.",
        ))
    if changes:
        connection.execute(
            "UPDATE tickets SET priority = ?, assignee_id = ?, due_on = ?, revision = revision + 1 WHERE id = ?",
            (priority, assignee_id, due, row["id"]),
        )
        for kind, comment in changes:
            event(connection, row["id"], kind, comment)


def change_status(connection, row, form, errors):
    current = row["status"]
    target = form.get("status")
    if target not in TRANSITIONS[current]:
        errors["status"] = "Такой переход для текущего статуса недоступен."
        return
    comment = text_field(form, "comment", errors, 2000, required=current == "done")
    result = completed = None
    if target == "active":
        missing = []
        if not row["assignee_id"]:
            missing.append("исполнителя")
        if not row["due_on"]:
            missing.append("срок")
        if missing:
            errors["status"] = f"Перед переходом в работу укажите {' и '.join(missing)} в параметрах заявки."
    if target == "done":
        result = text_field(form, "result", errors, 4000)
        completed = iso_date(form.get("completed_on", ""), "completed_on", errors, required=True)
    if errors:
        return
    connection.execute(
        "UPDATE tickets SET status = ?, result = ?, completed_on = ?, revision = revision + 1 WHERE id = ?",
        (target, result, completed, row["id"]),
    )
    details = [f"{STATUSES[current]} → {STATUSES[target]}."]
    if result:
        details.append(f"Дата завершения: {completed}. Результат: {result}")
    if comment:
        details.append(comment)
    event(connection, row["id"], "reopened" if current == "done" else "status", "\n".join(details))
