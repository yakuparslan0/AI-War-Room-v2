"""Karardan uygulamaya köprü: yerel proje klasörü seçimi/doğrulaması, .warroom_task.md, pano, VS Code, terminal.

Güvenlik ilkeleri:
- Yalnızca kimliği doğrulanmış WS komutlarından çağrılır (token + Origin + Host).
- Kabuk (shell) kullanılmaz; yol hiçbir komut satırına yorumlanarak gömülmez (liste argümanı / cwd).
- Yazılan tek dosya: <klasör>/.warroom_task.md (sembolik bağ reddedilir; bize ait olmayan mevcut dosya yedeklenir).
- Disk kökü ve sistem klasörleri proje klasörü olarak kabul edilmez.
- Uygulama promptu ASLA otomatik çalıştırılmaz; kullanıcı terminalde kendisi yapıştırıp başlatır.
"""
from __future__ import annotations

import asyncio
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import quote

TASK_FILENAME = ".warroom_task.md"
TASK_MARKER = "<!-- warroom-task -->"
_CMD_UNSAFE = re.compile(r'[&|<>^%!"]')
SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
# Claude Code eklentisinin resmi derin baglantisi (eklentinin package.json/extension.js'inde dogrulandi): /open?prompt=...
CLAUDE_URI_BASE = "vscode://anthropic.claude-code/open?prompt="
MAX_URI_LEN = 7000  # komut satiri/URL sinirlarinin cok altinda
POINTER_PROMPT = f"`{TASK_FILENAME}` dosyasını oku ve içindeki uygulama görevini adım adım uygula."
IS_WIN = sys.platform == "win32"

_PICKER_SCRIPT = (
    "import sys, tkinter\n"
    "from tkinter import filedialog\n"
    "root = tkinter.Tk(); root.withdraw()\n"
    "try:\n"
    "    root.attributes('-topmost', True)\n"
    "except Exception:\n"
    "    pass\n"
    "p = filedialog.askdirectory(title='Proje klasörünü seçin', initialdir=(sys.argv[1] or None), mustexist=True)\n"
    "sys.stdout.buffer.write((p or '').encode('utf-8'))\n"
)


class WorkspaceError(Exception):
    pass


# ---------------------------------------------------------------- doğrulama
def _protected_dirs() -> list[Path]:
    out: list[Path] = []
    for var in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramData"):
        v = os.environ.get(var)
        if v:
            out.append(Path(v))
    return out


def validate_workspace(path: str) -> Path:
    """Mevcut, mutlak, yazılabilir bir klasör olmalı; kök/sistem klasörleri reddedilir. Çözümlenmiş Path döner."""
    if not isinstance(path, str) or not path.strip():
        raise WorkspaceError("klasör yolu boş")
    raw = path.strip().strip('"')
    if len(raw) > 500 or "\x00" in raw:
        raise WorkspaceError("klasör yolu geçersiz")
    p = Path(raw)
    if not p.is_absolute():
        raise WorkspaceError("mutlak bir klasör yolu gerekli (örn. C:\\Projeler\\Kayak)")
    try:
        rp = p.resolve(strict=True)
    except (OSError, RuntimeError):
        raise WorkspaceError("klasör bulunamadı")
    if not rp.is_dir():
        raise WorkspaceError("seçilen yol bir klasör değil")
    if rp == Path(rp.anchor):
        raise WorkspaceError("disk kökü proje klasörü olarak seçilemez")
    for prot in _protected_dirs():
        try:
            rprot = prot.resolve()
        except OSError:
            continue
        if rp == rprot or rprot in rp.parents:
            raise WorkspaceError(f"sistem klasörü seçilemez: {rprot}")
    if rp == Path.home().resolve():
        raise WorkspaceError("kullanıcı ana klasörünün kendisi seçilemez; bir proje alt klasörü seçin")
    if not os.access(rp, os.W_OK):
        raise WorkspaceError("klasöre yazma izni yok")
    return rp


# ---------------------------------------------------------------- görev dosyası
def write_task_file(workspace: Path, prompt: str) -> Path:
    """<workspace>/.warroom_task.md yazar. Bize ait olmayan mevcut dosyayı önce yedekler; sembolik bağı reddeder."""
    target = workspace / TASK_FILENAME
    tmp = workspace / (TASK_FILENAME + ".tmp")
    try:
        if target.is_symlink() or tmp.is_symlink():
            raise WorkspaceError(f"{TASK_FILENAME} sembolik bağ; güvenlik nedeniyle yazılmadı")
        if target.exists():
            existing = target.read_text(encoding="utf-8", errors="replace")
            if not existing.startswith(TASK_MARKER):
                backup = workspace / f"{TASK_FILENAME}.bak-{time.strftime('%Y%m%d-%H%M%S')}"
                shutil.copy2(target, backup)
        tmp.write_text(f"{TASK_MARKER}\n{prompt.strip()}\n", encoding="utf-8", newline="\n")
        os.replace(tmp, target)
    except WorkspaceError:
        raise
    except OSError as exc:
        raise WorkspaceError(f"{TASK_FILENAME} yazılamadı: {exc.strerror or exc}")
    return target


# ---------------------------------------------------------------- VS Code
def find_vscode() -> str | None:
    """Code.exe (tercih) veya code.cmd yolunu bulur."""
    env = os.environ.get("WARROOM_VSCODE")
    if env and Path(env).exists():
        return env
    cmd = shutil.which("code")
    if cmd:
        exe = Path(cmd).resolve().parent.parent / "Code.exe"  # <kurulum>/bin/code.cmd -> <kurulum>/Code.exe
        if exe.exists():
            return str(exe)
    for base in (os.environ.get("LOCALAPPDATA"), os.environ.get("ProgramFiles")):
        if base:
            exe = Path(base) / "Programs" / "Microsoft VS Code" / "Code.exe" if "Local" in base else Path(base) / "Microsoft VS Code" / "Code.exe"
            if exe.exists():
                return str(exe)
    return cmd


def _detached_flags() -> int:
    return (getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)) if IS_WIN else 0


# ---------------------------------------------------------------- dış dünya
class Launcher:
    """Pencere / süreç / pano işlemleri. Testlerde sahtesiyle değiştirilir."""

    async def pick_folder(self, initial: str | None = None) -> str | None:
        """Yerel klasör seçici penceresini ayrı bir süreçte açar (tkinter ana iş parçacığı gerektirir)."""
        def run() -> str | None:
            try:
                r = subprocess.run([sys.executable, "-I", "-c", _PICKER_SCRIPT, initial or ""], capture_output=True,
                                   timeout=600, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if IS_WIN else 0)
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise WorkspaceError(f"klasör seçici çalıştırılamadı: {exc}")
            if r.returncode != 0:
                raise WorkspaceError("klasör seçici kullanılamıyor (tkinter yok olabilir)")
            return r.stdout.decode("utf-8", errors="replace").strip() or None
        return await asyncio.to_thread(run)

    def copy(self, text: str) -> bool:
        """Panoya UTF-8 olarak kopyalar (Windows: PowerShell Set-Clipboard, stdin üzerinden)."""
        try:
            if IS_WIN:
                script = ("[Console]::InputEncoding=[System.Text.Encoding]::UTF8; "
                          "$t=[Console]::In.ReadToEnd(); Set-Clipboard -Value $t")
                r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                                   input=text.encode("utf-8"), capture_output=True, timeout=20,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                return r.returncode == 0
            for tool in (["pbcopy"], ["wl-copy"], ["xclip", "-selection", "clipboard"]):
                if shutil.which(tool[0]):
                    return subprocess.run(tool, input=text.encode("utf-8"), timeout=10).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            pass
        return False

    def open_vscode(self, workspace: Path) -> tuple[bool, str]:
        exe = find_vscode()
        if not exe:
            return False, "VS Code bulunamadı (code komutu PATH'te değil)"
        if exe.lower().endswith((".cmd", ".bat")) and _CMD_UNSAFE.search(str(workspace)):
            return False, "klasör yolu özel karakter içerdiği için code.cmd ile güvenle açılamadı"
        try:
            subprocess.Popen([exe, str(workspace)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, close_fds=True, creationflags=_detached_flags())
        except OSError as exc:
            return False, f"VS Code başlatılamadı: {exc.strerror or exc}"
        return True, exe

    def send_to_claude_code(self, workspace: Path, prompt: str, send_enter: bool = True) -> tuple[str, str]:
        """Klasoru VS Code'da acar, Claude Code panelini acip promptu doldurur ve (dogrulanmis pencereye) Enter gonderir.

        Donus: ("sent" | "prefilled" | "failed", bilgi). "failed"da HICBIR tus gonderilmemistir.
        Harici terminal/PowerShell penceresi acilmaz (betik gizli calisir).
        """
        exe = find_vscode()
        if not exe:
            return "failed", "VS Code bulunamadı (code komutu PATH'te değil)"
        if exe.lower().endswith((".cmd", ".bat")):
            return "failed", "Code.exe bulunamadı (yalnızca code.cmd var); derin bağlantı için Code.exe gerekir"
        script = SCRIPTS_DIR / "vscode_claude_send.ps1"
        if not script.exists():
            return "failed", f"{script.name} bulunamadı"
        ok, info = self.open_vscode(workspace)   # klasoru ac / mevcut pencereyi one getir
        if not ok:
            return "failed", info
        uri, _pointer = build_claude_uri(prompt)
        args = ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script),
                "-Folder", str(workspace), "-CodeExe", exe, "-Uri", uri, "-TimeoutSec", "40"]
        if not send_enter:
            args.append("-NoEnter")
        try:
            r = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if IS_WIN else 0)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return "failed", f"gönderim betiği çalıştırılamadı: {exc}"
        if r.returncode == 0:
            last = ((r.stdout or "").strip().splitlines() or [""])[-1]
            return ("sent" if send_enter else "prefilled"), last
        if r.returncode == 4:
            return "failed", "VS Code penceresi doğrulanamadı veya öne getirilemedi; HİÇBİR tuş gönderilmedi"
        if r.returncode == 5:
            return "failed", "Claude Code bağlantısı (vscode://) açılamadı; HİÇBİR tuş gönderilmedi"
        if r.returncode == 6:
            return "prefilled", "Gönderimden önce pencere odağı değişti; prompt Claude Code'da hazır olabilir ama Enter basılmadı"
        return "failed", f"beklenmeyen hata (kod {r.returncode})"

    def open_terminal(self, workspace: Path) -> tuple[bool, str]:
        """Hedef klasörde yeni bir konsol penceresinde `claude` CLI'yi hazır başlatır (istem OTOMATİK gönderilmez)."""
        if not shutil.which("claude"):
            return False, "claude CLI bulunamadı (PATH'te değil)"
        if not IS_WIN:
            return False, "yeni terminal penceresi yalnızca Windows'ta desteklenir"
        try:
            subprocess.Popen(["cmd.exe", "/k", "claude"], cwd=str(workspace), close_fds=True,
                             creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))
        except OSError as exc:
            return False, f"terminal açılamadı: {exc.strerror or exc}"
        return True, "claude"


def build_claude_uri(prompt: str) -> tuple[str, bool]:
    """(uri, kisaltildi_mi). Prompt cok uzunsa gorev dosyasini isaret eden kisa bir istem kullanilir (URI siniri)."""
    uri = CLAUDE_URI_BASE + quote(prompt.strip(), safe="")
    if len(uri) <= MAX_URI_LEN:
        return uri, False
    return CLAUDE_URI_BASE + quote(POINTER_PROMPT, safe=""), True


def run_launch(workspace: Path, prompt: str, launcher: Launcher, open_terminal: bool = False, mode: str = "prepare") -> dict:
    """Gorev dosyasini yaz, panoya kopyala, VS Code'u ac.

    mode="prepare": yalniz hazirla (dosya + pano + VS Code); istege bagli (eski) yeni terminal.
    mode="send"   : ayrica Claude Code paneline dogrudan gonder (dogrulanmis VS Code penceresine Enter).
    Hata toplar, durmaz; dosya yazimi basarisizsa WorkspaceError yukselir.
    """
    task_file = write_task_file(workspace, prompt)  # asil cikti; basarisizsa WorkspaceError yukselir
    clipboard_ok = launcher.copy(prompt.strip())     # her modda yedek olarak panoya da kopyalanir
    warnings: list[str] = []
    claude_status = ""
    terminal_ok = False

    if mode == "send":
        claude_status, info = launcher.send_to_claude_code(workspace, prompt)
        vscode_ok = claude_status in ("sent", "prefilled")
        pano = "panoda da duruyor" if clipboard_ok else "panoya KOPYALANAMADI"
        if claude_status == "sent":
            msg = (f"Proje klasörü VS Code'da açıldı ve uygulama promptu Claude Code'a gönderildi "
                   f"({TASK_FILENAME} oluşturuldu; prompt {pano}).")
        elif claude_status == "prefilled":
            msg = (f"Claude Code'da prompt hazır ancak Enter otomatik basılmadı; VS Code'da Enter'a basarak gönderin "
                   f"({TASK_FILENAME} oluşturuldu; prompt {pano}).")
            warnings.append(info)
        else:
            msg = (f"VS Code'a doğrudan gönderilemedi: {info}. Prompt {pano} ve {TASK_FILENAME} oluşturuldu; "
                   f"Claude Code paneline Ctrl+V ile yapıştırabilirsiniz.")
    else:
        vscode_ok, vscode_info = launcher.open_vscode(workspace)
        terminal_ok, terminal_info = (launcher.open_terminal(workspace) if open_terminal else (False, ""))
        done = []
        if vscode_ok:
            done.append("Proje klasörü VS Code'da açıldı")
        done.append("uygulama promptu panoya kopyalandı" if clipboard_ok else "uygulama promptu panoya KOPYALANAMADI")
        done.append(f"{TASK_FILENAME} oluşturuldu")
        msg = ", ".join(done) + "."
        if terminal_ok:
            msg += " Yeni terminal penceresinde `claude` hazır; Ctrl+V ile promptu yapıştırıp başlatabilirsiniz."
        else:
            msg += " VS Code'daki Claude Code paneline Ctrl+V ile yapıştırabilirsiniz."
        if not vscode_ok:
            warnings.append(vscode_info)
        if open_terminal and not terminal_ok:
            warnings.append(terminal_info)
    if not clipboard_ok:
        warnings.append(f"Pano kullanılamadı; promptu {TASK_FILENAME} dosyasından alabilirsiniz")
    return {"workspace_path": str(workspace), "task_file": str(task_file), "clipboard_ok": clipboard_ok, "mode": mode,
            "vscode_ok": vscode_ok, "terminal_ok": terminal_ok, "claude_status": claude_status, "sent": claude_status == "sent",
            "message": msg, "warnings": warnings, "claude_found": bool(shutil.which("claude"))}
