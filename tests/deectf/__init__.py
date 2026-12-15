"""DeeCTF feature tests. Shared bits for the files in this folder."""

from tests.helpers import login_as_user


def admin(app):
    return login_as_user(app, name="admin")


def nonce(client):
    with client.session_transaction() as s:
        return s["nonce"]


def post_form(client, url, **form):
    return client.post(url, data=dict(form, nonce=nonce(client)))


class SyncThread:
    """Drop-in for threading.Thread that runs the target inline (in-memory SQLite + background jobs don't mix)."""

    def __init__(self, target=None, args=(), kwargs=None, daemon=None):
        self.target, self.args, self.kwargs = target, args, kwargs or {}

    def start(self):
        self.target(*self.args, **self.kwargs)
