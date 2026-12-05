"""Add the local owner without rewriting any historical foreign keys."""
from uuid import uuid4

from app.models import utcnow


def upgrade(conn, settings):
    conn.execute("INSERT OR IGNORE INTO users(id,username,password_hash,role,active,created_at) VALUES(?, 'local', '!', 'admin', 1, ?)", (str(uuid4()), utcnow()))
    conn.execute("UPDATE users SET role='admin',active=1 WHERE username='local'")
