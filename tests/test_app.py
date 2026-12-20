import csv
import io
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

from app import create_app


class TicketTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.settings = {"TESTING": True, "DATABASE": Path(directory.name) / "test.sqlite3", "SECRET_KEY": "testing"}
        clock = patch("app.today", return_value=date(2026, 12, 20))
        clock.start()
        self.addCleanup(clock.stop)
        self.app = create_app(self.settings)
        self.client = self.app.test_client()
        self.client.get("/")
        self.post("/assignees", name="Исполнитель")

    def post(self, url, client=None, **data):
        browser = client if client is not None else self.client
        with browser.session_transaction() as state:
            data["csrf_token"] = state["csrf_token"]
        return browser.post(url, data=data)

    def sql(self, query):
        connection = sqlite3.connect(self.settings["DATABASE"])
        try:
            return connection.execute(query).fetchall()
        finally:
            connection.close()

    def create(self, client=None, **changes):
        data = {
            "client_id": "new", "client_name": "Учебный клиент", "contact": "client@example.invalid",
            "subject": "Проверка", "description": "Учебная заявка", "created_on": "2026-12-18",
            "priority": "high", "assignee_id": "1", "due_on": "2026-12-19",
        }
        data.update(changes)
        return self.post("/tickets/new", client=client, **data)

    def test_overdue_complete_reopen_and_restart(self):
        self.assertEqual(self.create().status_code, 303)
        self.assertEqual(self.post("/tickets/1/transition", status="active", revision="1").status_code, 303)
        self.assertIn("Просрочена", self.client.get("/?overdue=1").get_data(as_text=True))
        rejected = self.post("/tickets/1/transition", status="done", revision="2", result=" ", completed_on="2026-02-31")
        self.assertEqual(rejected.status_code, 422)
        self.assertIn("Введите корректную дату", rejected.get_data(as_text=True))
        self.assertEqual(self.sql("SELECT status, revision FROM tickets"), [("active", 2)])
        self.assertEqual(len(self.sql("SELECT id FROM events")), 2)

        finished = self.post("/tickets/1/transition", status="done", revision="2",
                             result="Работа принята", completed_on="2026-12-20")
        self.assertEqual(finished.status_code, 303)
        fresh = create_app(self.settings).test_client()
        self.assertIn("Найдено: 0", fresh.get("/?overdue=1").get_data(as_text=True))
        card = fresh.get("/tickets/1").get_data(as_text=True)
        self.assertIn("Работа принята", card)
        self.assertIn("История изменений", card)
        self.assertIn("В работе → Выполнена", card)
        self.assertIn('<progress class="done" value="1"', fresh.get("/summary").get_data(as_text=True))
        self.assertEqual(self.post("/tickets/1/transition", status="active", revision="3").status_code, 422)
        self.assertEqual(self.post("/tickets/1/transition", status="active", revision="3", comment="Повторная проверка").status_code, 303)
        self.assertIn("Просрочена", fresh.get("/?overdue=1").get_data(as_text=True))
        self.assertIn("Работа принята", fresh.get("/tickets/1").get_data(as_text=True))

    def test_missing_assignment_and_forbidden_transitions(self):
        self.create(assignee_id="")
        rejected = self.post("/tickets/1/transition", status="active", revision="1")
        self.assertEqual(rejected.status_code, 422)
        self.assertIn("укажите исполнителя", rejected.get_data(as_text=True))
        self.assertEqual(self.post("/tickets/1/transition", status="done", revision="1").status_code, 422)
        self.assertEqual(self.post("/tickets/1/transition", status="cancelled", revision="1").status_code, 303)
        self.assertEqual(self.post("/tickets/1/transition", status="active", revision="2").status_code, 422)
        self.assertIn("Найдено: 0", self.client.get("/?overdue=1").get_data(as_text=True))

    def test_export_matches_inclusive_filters_and_escapes_cells(self):
        self.create(subject=" =2+2", priority="low")
        self.create(subject="<учебная тема>", priority="high")
        self.create(subject="На другой срок", due_on="2026-12-20")
        filters = "?status=new&assignee_id=1&due_from=2026-12-19&due_to=2026-12-19&overdue=1"
        journal = self.client.get("/" + filters).get_data(as_text=True)
        self.assertIn("Найдено: 2", journal)
        self.assertIn("&lt;учебная тема&gt;", journal)
        self.assertNotIn("На другой срок", journal)
        exported = self.client.get("/tickets/export" + filters)
        rows = list(csv.DictReader(io.StringIO(exported.data.decode("utf-8-sig")), delimiter=";"))
        self.assertEqual([row["Тема"] for row in rows], ["<учебная тема>", "'=2+2"])
        self.assertTrue(all(row["Просрочена"] == "Да" for row in rows))
        self.assertEqual(self.client.get("/tickets/export?due_from=2026-99-99").status_code, 422)
        self.assertIn("Найдено: 0", self.client.get("/?due_from=2026-12-20&overdue=1").get_data(as_text=True))

    def test_failed_creation_and_csrf_leave_records_intact(self):
        self.assertEqual(self.create(client_name=" ", created_on="20261220").status_code, 422)
        self.assertEqual(self.client.post("/assignees", data={"name": "Без токена"}).status_code, 400)
        self.assertEqual(self.client.post("/assignees", data={"csrf_token": "ошибка"}).status_code, 400)
        self.assertEqual(self.sql("SELECT count(*) FROM clients"), [(0,)])
        self.assertEqual(self.sql("SELECT count(*) FROM tickets"), [(0,)])
        self.assertEqual(self.sql("SELECT count(*) FROM assignees"), [(1,)])

    def test_deactivated_assignee_not_used_for_new_assignments(self):
        self.create()
        self.assertEqual(self.post("/assignees/1/activity", active="0").status_code, 303)
        self.assertEqual(self.create().status_code, 422)
        self.assertIn("Исполнитель", self.client.get("/tickets/1").get_data(as_text=True))
        response = self.post("/tickets/1/plan", priority="low", assignee_id="1", due_on="2026-12-19", revision="1")
        self.assertEqual(response.status_code, 303)
        self.assertIn("Изменён приоритет", self.client.get("/tickets/1").get_data(as_text=True))

    def test_concurrent_updates_do_not_overwrite_state(self):
        self.create()
        ready = Barrier(2, timeout=5)

        def transition(target):
            browser = self.app.test_client()
            browser.get("/tickets/1")
            ready.wait()
            return self.post("/tickets/1/transition", client=browser, status=target, revision="1").status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(transition, ["active", "cancelled"]))
        self.assertEqual(sorted(results), [303, 409])
        self.assertEqual(len(self.sql("SELECT id FROM events")), 2)
        self.assertEqual(self.sql("SELECT revision FROM tickets"), [(2,)])

    def test_seed_keeps_existing_records_and_adds_samples_once(self):
        self.create()
        runner = self.app.test_cli_runner()
        for _ in range(2):
            result = runner.invoke(args=["seed-demo"])
            self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(self.sql("SELECT count(*) FROM clients"), [(9,)])
        self.assertEqual(self.sql("SELECT count(*) FROM assignees"), [(4,)])
        self.assertEqual(self.sql("SELECT count(*) FROM tickets"), [(21,)])
        self.assertEqual(self.sql("SELECT subject FROM tickets WHERE id = 1"), [("Проверка",)])
        self.assertIn("Не открывается общий каталог", self.client.get("/?overdue=1").get_data(as_text=True))
