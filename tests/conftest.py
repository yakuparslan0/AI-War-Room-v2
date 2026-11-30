import pytest_asyncio

from app import database


@pytest_asyncio.fixture
async def db():
    conn = await database.connect(":memory:")
    yield conn
    await conn.close()


async def make_room(db, providers=("gemini", "claude"), shared=""):
    cur = await db.execute("INSERT INTO rooms (name, shared_context) VALUES ('t', ?)", (shared,))
    room_id = cur.lastrowid
    for i, p in enumerate(providers):
        await db.execute(
            "INSERT INTO room_agents (room_id, provider, role_name, turn_order) VALUES (?,?,?,?)",
            (room_id, p, f"{p}-rol", i),
        )
    await db.commit()
    return room_id


FAST_CFG = {"defaults": {"cooldown_seconds": 0, "timeout_seconds": 5, "max_transfer_chars": 4000}, "providers": {}}


class FakeLauncher:
    """app.workspace.Launcher'in sahtesi: klasor secici, pano, VS Code ve terminal cagrilarini kaydeder."""

    def __init__(self):
        self.pick_result = None      # pick_folder donusu
        self.pick_error = None       # WorkspaceError mesaji (secici kullanilamiyor)
        self.copied, self.vscode, self.terminals, self.pick_calls = [], [], [], []
        self.clipboard_ok, self.vscode_ok, self.terminal_ok = True, True, True
        self.sent = []                       # send_to_claude_code cagrilari: (klasor, prompt)
        self.send_status, self.send_info = "sent", "GONDERILDI"

    async def pick_folder(self, initial=None):
        from app.workspace import WorkspaceError
        self.pick_calls.append(initial)
        if self.pick_error:
            raise WorkspaceError(self.pick_error)
        return self.pick_result

    def copy(self, text):
        self.copied.append(text)
        return self.clipboard_ok

    def open_vscode(self, workspace):
        self.vscode.append(str(workspace))
        return self.vscode_ok, ("Code.exe" if self.vscode_ok else "VS Code bulunamadı")

    def send_to_claude_code(self, workspace, prompt, send_enter=True):
        self.sent.append((str(workspace), prompt))
        return self.send_status, self.send_info

    def open_terminal(self, workspace):
        self.terminals.append(str(workspace))
        return self.terminal_ok, ("claude" if self.terminal_ok else "claude CLI bulunamadı")
