CREATE TABLE IF NOT EXISTS clients (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    contact TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS assignees (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1))
);

CREATE TABLE IF NOT EXISTS tickets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    number TEXT NOT NULL UNIQUE,
    client_id INTEGER NOT NULL REFERENCES clients(id),
    subject TEXT NOT NULL,
    description TEXT NOT NULL,
    created_on TEXT NOT NULL,
    priority TEXT NOT NULL CHECK (priority IN ('low', 'normal', 'high')),
    assignee_id INTEGER REFERENCES assignees(id),
    due_on TEXT,
    status TEXT NOT NULL DEFAULT 'new' CHECK (status IN ('new', 'active', 'done', 'cancelled')),
    result TEXT,
    completed_on TEXT,
    revision INTEGER NOT NULL DEFAULT 1,
    CHECK (status NOT IN ('active', 'done') OR (assignee_id IS NOT NULL AND due_on IS NOT NULL)),
    CHECK (
        (status = 'done' AND result IS NOT NULL AND completed_on IS NOT NULL)
        OR (status <> 'done' AND result IS NULL AND completed_on IS NULL)
    )
);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY,
    ticket_id INTEGER NOT NULL REFERENCES tickets(id),
    occurred_at TEXT NOT NULL,
    kind TEXT NOT NULL,
    comment TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS demo_batches (
    name TEXT PRIMARY KEY
);

CREATE INDEX IF NOT EXISTS tickets_status_due ON tickets (status, due_on);
CREATE INDEX IF NOT EXISTS tickets_assignee ON tickets (assignee_id);
CREATE INDEX IF NOT EXISTS events_ticket ON events (ticket_id, id);
