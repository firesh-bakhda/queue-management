import asyncio
import secrets
import sqlite3

import socketio
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from logger import YamlLogger

# One dedicated log file per event / endpoint under logs/
_log_system         = YamlLogger("system")
_log_http           = YamlLogger("http_views")
_log_connect        = YamlLogger("connect")
_log_mobile_ticket  = YamlLogger("mobile_ticket")
_log_cancel_ticket  = YamlLogger("cancel_mobile_ticket")
_log_call_next      = YamlLogger("counter_call_next")
_log_recall         = YamlLogger("counter_recall")
_log_admin_skip     = YamlLogger("admin_skip")
_log_reset_queue    = YamlLogger("admin_reset_queue")
_log_update_config  = YamlLogger("admin_update_config")
_log_set_org        = YamlLogger("admin_set_org_name")
_log_set_url        = YamlLogger("admin_set_public_url")
_log_add_group      = YamlLogger("admin_add_group")
_log_del_group      = YamlLogger("admin_delete_group")
_log_add_counter    = YamlLogger("admin_add_counter")
_log_del_counter    = YamlLogger("admin_delete_counter")
_log_set_direction  = YamlLogger("admin_set_counter_direction")
_log_printer_config = YamlLogger("admin_update_printer_config")
_log_test_print     = YamlLogger("admin_test_print")
_log_kiosk_print    = YamlLogger("kiosk_print_ticket")

DATABASE = 'multi_counter_queue.db'

# Single-use secure admin token generated fresh on application initialization
ADMIN_TOKEN = secrets.token_urlsafe(16)
print("\n" + "="*70)
print(" SECURITY WARNING: YOUR ADMIN & CONFIGURATION RUNTIME TOKEN IS:")
print(f" {ADMIN_TOKEN}")
print("="*70 + "\n")
_log_system.info("Application process started", admin_token_hint=ADMIN_TOKEN[:4] + "****")

def init_db():
    _log_system.info("init_db started")
    with sqlite3.connect(DATABASE) as conn:
        cursor = conn.cursor()

        cursor.execute('''
            CREATE TABLE IF NOT EXISTS global_settings (
                id INTEGER PRIMARY KEY,
                qr_kiosk_enabled INTEGER,
                sound_alerts_enabled INTEGER
            )
        ''')

        cursor.execute('''
            CREATE TABLE IF NOT EXISTS groups (
                group_id INTEGER PRIMARY KEY AUTOINCREMENT,
                group_name TEXT NOT NULL,
                last_issued_ticket INTEGER DEFAULT 0
            )
        ''')

        cursor.execute('''
            CREATE TABLE IF NOT EXISTS counters (
                counter_id INTEGER PRIMARY KEY AUTOINCREMENT,
                counter_name TEXT NOT NULL,
                group_id INTEGER REFERENCES groups(group_id),
                current_serving_number INTEGER DEFAULT 0
            )
        ''')

        # Migration: add group_id to existing counters table if column is missing
        try:
            cursor.execute("ALTER TABLE counters ADD COLUMN group_id INTEGER REFERENCES groups(group_id)")
        except sqlite3.OperationalError:
            pass

        # Migration: add public_base_url to global_settings if missing
        try:
            cursor.execute("ALTER TABLE global_settings ADD COLUMN public_base_url TEXT DEFAULT ''")
        except sqlite3.OperationalError:
            pass

        # Migration: add show_arrows to global_settings if missing
        try:
            cursor.execute("ALTER TABLE global_settings ADD COLUMN show_arrows INTEGER DEFAULT 1")
        except sqlite3.OperationalError:
            pass

        # Migration: add org_name to global_settings if missing
        try:
            cursor.execute("ALTER TABLE global_settings ADD COLUMN org_name TEXT DEFAULT ''")
        except sqlite3.OperationalError:
            pass

        # Migration: thermal printer settings
        for col_sql in [
            "ALTER TABLE global_settings ADD COLUMN thermal_printer_enabled INTEGER DEFAULT 0",
            "ALTER TABLE global_settings ADD COLUMN printer_interface TEXT DEFAULT 'usb'",
            "ALTER TABLE global_settings ADD COLUMN printer_usb_vendor TEXT DEFAULT ''",
            "ALTER TABLE global_settings ADD COLUMN printer_usb_product TEXT DEFAULT ''",
            "ALTER TABLE global_settings ADD COLUMN printer_serial_port TEXT DEFAULT ''",
            "ALTER TABLE global_settings ADD COLUMN printer_serial_baud INTEGER DEFAULT 9600",
            "ALTER TABLE global_settings ADD COLUMN printer_network_host TEXT DEFAULT ''",
            "ALTER TABLE global_settings ADD COLUMN printer_network_port INTEGER DEFAULT 9100",
        ]:
            try:
                cursor.execute(col_sql)
            except sqlite3.OperationalError:
                pass

        # Migration: add direction to counters if missing
        try:
            cursor.execute("ALTER TABLE counters ADD COLUMN direction TEXT DEFAULT ''")
        except sqlite3.OperationalError:
            pass

        # Seed global settings
        cursor.execute("SELECT COUNT(*) FROM global_settings")
        if cursor.fetchone()[0] == 0:
            cursor.execute(
                "INSERT INTO global_settings (id, qr_kiosk_enabled, sound_alerts_enabled, public_base_url, show_arrows) VALUES (1, 1, 1, '', 1)"
            )

        # Seed default group and stations
        cursor.execute("SELECT COUNT(*) FROM groups")
        if cursor.fetchone()[0] == 0:
            cursor.execute("INSERT INTO groups (group_name, last_issued_ticket) VALUES ('Group A', 0)")
            gid = cursor.lastrowid
            cursor.execute("INSERT INTO counters (counter_name, group_id, current_serving_number) VALUES ('Station 1', ?, 0)", (gid,))
            cursor.execute("INSERT INTO counters (counter_name, group_id, current_serving_number) VALUES ('Station 2', ?, 0)", (gid,))
            cursor.execute("INSERT INTO counters (counter_name, group_id, current_serving_number) VALUES ('Station 3', ?, 0)", (gid,))
        else:
            # Migrate orphaned counters (no group_id) to the first group
            cursor.execute("SELECT group_id FROM groups ORDER BY group_id LIMIT 1")
            row = cursor.fetchone()
            if row:
                cursor.execute("UPDATE counters SET group_id = ? WHERE group_id IS NULL", (row[0],))

        conn.commit()
    _log_system.info("init_db complete")

def get_system_state():
    with sqlite3.connect(DATABASE) as conn:
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()

        cursor.execute("SELECT qr_kiosk_enabled, sound_alerts_enabled, public_base_url, show_arrows, org_name, thermal_printer_enabled, printer_interface, printer_usb_vendor, printer_usb_product, printer_serial_port, printer_serial_baud, printer_network_host, printer_network_port FROM global_settings WHERE id = 1")
        g_row = cursor.fetchone()

        cursor.execute("SELECT group_id, group_name, last_issued_ticket FROM groups ORDER BY group_id")
        group_rows = cursor.fetchall()

        groups = []
        for gr in group_rows:
            cursor.execute(
                "SELECT counter_id, counter_name, current_serving_number, group_id, direction FROM counters WHERE group_id = ? ORDER BY counter_id",
                (gr["group_id"],)
            )
            groups.append({
                "group_id": gr["group_id"],
                "group_name": gr["group_name"],
                "last_issued_ticket": gr["last_issued_ticket"],
                "counters": [dict(c) for c in cursor.fetchall()]
            })

        return {
            "qr_kiosk_enabled": bool(g_row["qr_kiosk_enabled"]),
            "sound_alerts_enabled": bool(g_row["sound_alerts_enabled"]),
            "public_base_url": g_row["public_base_url"] or "",
            "show_arrows": bool(g_row["show_arrows"]),
            "org_name": g_row["org_name"] or "",
            "thermal_printer_enabled": bool(g_row["thermal_printer_enabled"]),
            "printer_interface": g_row["printer_interface"] or "usb",
            "printer_usb_vendor": g_row["printer_usb_vendor"] or "",
            "printer_usb_product": g_row["printer_usb_product"] or "",
            "printer_serial_port": g_row["printer_serial_port"] or "",
            "printer_serial_baud": g_row["printer_serial_baud"] or 9600,
            "printer_network_host": g_row["printer_network_host"] or "",
            "printer_network_port": g_row["printer_network_port"] or 9100,
            "groups": groups
        }

# --- FASTAPI + SOCKETIO SETUP ---
init_db()
_log_system.info("Server setup complete")
sio = socketio.AsyncServer(async_mode='asgi', cors_allowed_origins='*')
fastapi_app = FastAPI()
fastapi_app.mount("/static", StaticFiles(directory="static"), name="static")
templates = Jinja2Templates(directory="templates")

# --- VIEW PORT ENDPOINTS ---
@fastapi_app.get('/display', response_class=HTMLResponse)
async def view_display(request: Request):
    _log_http.info("GET /display", client=request.client.host if request.client else None)
    return templates.TemplateResponse(request, 'display.html')

@fastapi_app.get('/controller', response_class=HTMLResponse)
async def view_controller(request: Request):
    _log_http.info("GET /controller", client=request.client.host if request.client else None)
    return templates.TemplateResponse(request, 'controller.html')

@fastapi_app.get('/kiosk', response_class=HTMLResponse)
async def view_kiosk(request: Request):
    _log_http.info("GET /kiosk", client=request.client.host if request.client else None)
    return templates.TemplateResponse(request, 'kiosk.html')

@fastapi_app.get('/mobile_ticket', response_class=HTMLResponse)
async def view_mobile(request: Request):
    _log_http.info("GET /mobile_ticket", client=request.client.host if request.client else None, group=request.query_params.get("group"))
    return templates.TemplateResponse(request, 'mobile.html')

@fastapi_app.get('/config', response_class=HTMLResponse)
async def view_config(request: Request):
    _log_http.info("GET /config", client=request.client.host if request.client else None)
    return templates.TemplateResponse(request, 'config.html')


# --- SOCKET EVENTS ---

@sio.event
async def connect(sid, environ):
    _log_connect.info("Client connected", sid=sid)
    await sio.emit('state_update', get_system_state(), to=sid)

@sio.event
async def request_mobile_ticket(sid, data):
    group_id = data.get('group_id') if data else None
    if group_id is None:
        _log_mobile_ticket.warning("Rejected – missing group_id", sid=sid)
        await sio.emit('notification_alert', {'msg': 'Invalid queue group.'}, to=sid)
        return
    group_id = int(group_id)
    state = get_system_state()
    if not state["qr_kiosk_enabled"]:
        _log_mobile_ticket.warning("Rejected – kiosk disabled by admin", sid=sid, group_id=group_id)
        await sio.emit('notification_alert', {'msg': 'Mobile queue registration has been suspended by an administrator.'}, to=sid)
        return

    with sqlite3.connect(DATABASE) as conn:
        cursor = conn.cursor()
        cursor.execute("UPDATE groups SET last_issued_ticket = last_issued_ticket + 1 WHERE group_id = ?", (group_id,))
        cursor.execute("SELECT last_issued_ticket FROM groups WHERE group_id = ?", (group_id,))
        new_ticket = cursor.fetchone()[0]
        conn.commit()

    _log_mobile_ticket.info("Mobile ticket issued", sid=sid, group_id=group_id, ticket_number=new_ticket)
    await sio.emit('state_update', get_system_state())
    await sio.emit('mobile_ticket_assigned', {"your_number": new_ticket, "group_id": group_id}, to=sid)

@sio.event
async def cancel_mobile_ticket(sid, data):
    ticket_num = data.get('number')
    _log_cancel_ticket.info("Mobile ticket cancelled by visitor", sid=sid, ticket_number=ticket_num)
    await sio.emit('state_update', get_system_state())

@sio.event
async def counter_call_next(sid, data):
    counter_id = int(data.get('counter_id'))
    _log_call_next.info("Call next requested", sid=sid, counter_id=counter_id)

    with sqlite3.connect(DATABASE) as conn:
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        cursor.execute("SELECT group_id FROM counters WHERE counter_id = ?", (counter_id,))
        row = cursor.fetchone()
        if not row:
            _log_call_next.warning("Counter not found", sid=sid, counter_id=counter_id)
            return
        group_id = row["group_id"]

        cursor.execute("SELECT last_issued_ticket FROM groups WHERE group_id = ?", (group_id,))
        last_issued = cursor.fetchone()["last_issued_ticket"]

        cursor.execute("SELECT COALESCE(MAX(current_serving_number), 0) as mx FROM counters WHERE group_id = ?", (group_id,))
        max_serving = cursor.fetchone()["mx"]

        next_number = max_serving + 1
        if next_number > last_issued:
            _log_call_next.warning("No pending customers in queue", sid=sid, counter_id=counter_id, group_id=group_id, last_issued=last_issued)
            await sio.emit('notification_alert', {'msg': 'No pending customers left in line.'}, to=sid)
            return

        cursor.execute("UPDATE counters SET current_serving_number = ? WHERE counter_id = ?", (next_number, counter_id))
        conn.commit()

    _log_call_next.info("Next customer called", sid=sid, counter_id=counter_id, number=next_number)
    await sio.emit('state_update', get_system_state())
    await sio.emit('trigger_audio_call', {"number": next_number, "counter_id": counter_id})

@sio.event
async def counter_recall(sid, data):
    counter_id = int(data.get('counter_id'))
    with sqlite3.connect(DATABASE) as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT current_serving_number FROM counters WHERE counter_id = ?", (counter_id,))
        num = cursor.fetchone()[0]
    if num > 0:
        _log_recall.info("Counter recall triggered", sid=sid, counter_id=counter_id, number=num)
        await sio.emit('trigger_audio_call', {"number": num, "counter_id": counter_id})
    else:
        _log_recall.warning("Recall skipped – no current number assigned", sid=sid, counter_id=counter_id)


# --- ADMIN EVENTS ---

@sio.event
async def admin_skip(sid, data):
    if data.get('token') != ADMIN_TOKEN:
        _log_admin_skip.warning("Auth failure", sid=sid)
        await sio.emit('auth_error', 'Invalid Token', to=sid)
        return
    counter_id = int(data.get('counter_id'))
    with sqlite3.connect(DATABASE) as conn:
        cursor = conn.cursor()
        cursor.execute("UPDATE counters SET current_serving_number = current_serving_number + 1 WHERE counter_id = ?", (counter_id,))
        conn.commit()
    _log_admin_skip.info("Counter number skipped", sid=sid, counter_id=counter_id)
    await sio.emit('state_update', get_system_state())

@sio.event
async def admin_reset_queue(sid, data):
    if data.get('token') != ADMIN_TOKEN:
        _log_reset_queue.warning("Auth failure", sid=sid)
        await sio.emit('auth_error', 'Invalid Token', to=sid)
        return
    target_num = int(data.get('target_number', 0))
    group_id = data.get('group_id')

    with sqlite3.connect(DATABASE) as conn:
        cursor = conn.cursor()
        if group_id is not None:
            group_id = int(group_id)
            cursor.execute("UPDATE groups SET last_issued_ticket = ? WHERE group_id = ?", (target_num, group_id))
            cursor.execute("UPDATE counters SET current_serving_number = ? WHERE group_id = ?", (target_num, group_id))
        else:
            cursor.execute("UPDATE groups SET last_issued_ticket = ?", (target_num,))
            cursor.execute("UPDATE counters SET current_serving_number = ?", (target_num,))
        conn.commit()
    _log_reset_queue.info("Queue reset", sid=sid, group_id=group_id, target_number=target_num)
    await sio.emit('state_update', get_system_state())

@sio.event
async def admin_update_config(sid, data):
    if data.get('token') != ADMIN_TOKEN:
        _log_update_config.warning("Auth failure", sid=sid)
        await sio.emit('auth_error', 'Invalid Token', to=sid)
        return
    key = data.get('key')
    val = int(data.get('value'))
    if key in ['qr_kiosk_enabled', 'sound_alerts_enabled', 'show_arrows', 'thermal_printer_enabled']:
        with sqlite3.connect(DATABASE) as conn:
            cursor = conn.cursor()
            cursor.execute(f"UPDATE global_settings SET {key} = ? WHERE id = 1", (val,))
            conn.commit()
        _log_update_config.info("Config key toggled", sid=sid, key=key, value=val)
        await sio.emit('state_update', get_system_state())
    else:
        _log_update_config.warning("Rejected – invalid config key", sid=sid, key=key)

@sio.event
async def admin_set_org_name(sid, data):
    if data.get('token') != ADMIN_TOKEN:
        _log_set_org.warning("Auth failure", sid=sid)
        await sio.emit('auth_error', 'Invalid Token', to=sid)
        return
    name = str(data.get('name', '')).strip()
    with sqlite3.connect(DATABASE) as conn:
        cursor = conn.cursor()
        cursor.execute("UPDATE global_settings SET org_name = ? WHERE id = 1", (name,))
        conn.commit()
    _log_set_org.info("Org name updated", sid=sid, org_name=name)
    await sio.emit('state_update', get_system_state())

@sio.event
async def admin_set_public_url(sid, data):
    if data.get('token') != ADMIN_TOKEN:
        _log_set_url.warning("Auth failure", sid=sid)
        await sio.emit('auth_error', 'Invalid Token', to=sid)
        return
    url = str(data.get('url', '')).strip().rstrip('/')
    with sqlite3.connect(DATABASE) as conn:
        cursor = conn.cursor()
        cursor.execute("UPDATE global_settings SET public_base_url = ? WHERE id = 1", (url,))
        conn.commit()
    _log_set_url.info("Public base URL updated", sid=sid, url=url)
    await sio.emit('state_update', get_system_state())

@sio.event
async def admin_add_group(sid, data):
    if data.get('token') != ADMIN_TOKEN:
        _log_add_group.warning("Auth failure", sid=sid)
        await sio.emit('auth_error', 'Invalid Token', to=sid)
        return
    name = str(data.get('name', '')).strip()
    if not name:
        _log_add_group.warning("Rejected – empty group name", sid=sid)
        return
    with sqlite3.connect(DATABASE) as conn:
        cursor = conn.cursor()
        cursor.execute("INSERT INTO groups (group_name, last_issued_ticket) VALUES (?, 0)", (name,))
        conn.commit()
    _log_add_group.info("Group added", sid=sid, group_name=name)
    await sio.emit('state_update', get_system_state())

@sio.event
async def admin_delete_group(sid, data):
    if data.get('token') != ADMIN_TOKEN:
        _log_del_group.warning("Auth failure", sid=sid)
        await sio.emit('auth_error', 'Invalid Token', to=sid)
        return
    group_id = int(data.get('group_id'))
    with sqlite3.connect(DATABASE) as conn:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM counters WHERE group_id = ?", (group_id,))
        cursor.execute("DELETE FROM groups WHERE group_id = ?", (group_id,))
        conn.commit()
    _log_del_group.info("Group deleted", sid=sid, group_id=group_id)
    await sio.emit('state_update', get_system_state())

@sio.event
async def admin_add_counter(sid, data):
    if data.get('token') != ADMIN_TOKEN:
        _log_add_counter.warning("Auth failure", sid=sid)
        await sio.emit('auth_error', 'Invalid Token', to=sid)
        return
    group_id = int(data.get('group_id'))
    name = str(data.get('name', '')).strip()
    if not name:
        _log_add_counter.warning("Rejected – empty counter name", sid=sid, group_id=group_id)
        return
    with sqlite3.connect(DATABASE) as conn:
        cursor = conn.cursor()
        cursor.execute("INSERT INTO counters (counter_name, group_id, current_serving_number) VALUES (?, ?, 0)", (name, group_id))
        conn.commit()
    _log_add_counter.info("Counter added", sid=sid, group_id=group_id, counter_name=name)
    await sio.emit('state_update', get_system_state())

@sio.event
async def admin_delete_counter(sid, data):
    if data.get('token') != ADMIN_TOKEN:
        _log_del_counter.warning("Auth failure", sid=sid)
        await sio.emit('auth_error', 'Invalid Token', to=sid)
        return
    counter_id = int(data.get('counter_id'))
    with sqlite3.connect(DATABASE) as conn:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM counters WHERE counter_id = ?", (counter_id,))
        conn.commit()
    _log_del_counter.info("Counter deleted", sid=sid, counter_id=counter_id)
    await sio.emit('state_update', get_system_state())

@sio.event
async def admin_set_counter_direction(sid, data):
    if data.get('token') != ADMIN_TOKEN:
        _log_set_direction.warning("Auth failure", sid=sid)
        await sio.emit('auth_error', 'Invalid Token', to=sid)
        return
    counter_id = int(data.get('counter_id'))
    direction = str(data.get('direction', '')).strip()
    if direction not in ('', 'up', 'left', 'right'):
        _log_set_direction.warning("Invalid direction value", sid=sid, counter_id=counter_id, direction=direction)
        return
    with sqlite3.connect(DATABASE) as conn:
        cursor = conn.cursor()
        cursor.execute("UPDATE counters SET direction = ? WHERE counter_id = ?", (direction, counter_id))
        conn.commit()
    _log_set_direction.info("Counter direction set", sid=sid, counter_id=counter_id, direction=direction or "none")
    await sio.emit('state_update', get_system_state())


# --- THERMAL PRINTER UTILITIES ---

# Receipt column width (chars) for virtual preview
_RECEIPT_WIDTH = 20   # 30 mm × 30 mm paper → ~20 chars at 203 DPI


def _receipt_line(text: str = "", align: str = "center") -> str:
    if align == "center":
        return text.center(_RECEIPT_WIDTH)
    if align == "right":
        return text.rjust(_RECEIPT_WIDTH)
    return text.ljust(_RECEIPT_WIDTH)


def _render_test_preview(org_name: str = "") -> str:
    """ASCII simulation of the test page on 30 mm × 30 mm paper (~20 cols)."""
    from datetime import datetime as _dt
    W   = _RECEIPT_WIDTH
    sep = "═" * W
    now = _dt.now().strftime("%d %b %y  %H:%M")
    hdr = (org_name.upper() if org_name else "QUEUE SYSTEM")[:W]
    lines = [
        sep,
        hdr.center(W),              # bold + double-height on printer
        now.center(W),
        "─" * W,
        "TEST PRINT".center(W),
        "─" * W,
        "  ✔ Printer OK".ljust(W),
        "  ✔ All systems go".ljust(W),
        sep,
        "✂  cut here  ✂".center(W),
    ]
    return "\n".join(lines)


def _render_ticket_preview(group_name: str, ticket_number: int,
                           org_name: str = "", ahead_count: int = 0) -> str:
    """ASCII simulation of a queue ticket on 30 mm × 30 mm paper (~20 cols).

    On the physical printer the org name prints at double-height bold and
    the queue number at double-height + double-width (~4× normal size).
    """
    from datetime import datetime as _dt
    W       = _RECEIPT_WIDTH
    sep     = "═" * W
    now     = _dt.now().strftime("%d %b %y  %H:%M")
    hdr     = (org_name.upper() if org_name else "QUEUE SYSTEM")[:W]
    num_str = f"{ticket_number:03d}"
    box_in  = W - 2                      # interior width of the number box

    ahead_line = (
        "You're next!".center(W)
        if ahead_count == 0
        else f"Ahead of you: {ahead_count}".center(W)
    )

    lines = [
        sep,
        hdr.center(W),                          # ← bold + bigger on printer
        now.center(W),                           # ← small font on printer
        "",
        "┌" + "─" * box_in + "┐",
        "│" + num_str.center(box_in) + "│",     # ← 4× size on printer
        "└" + "─" * box_in + "┘",
        "",
        ahead_line,
        "Thank you for your".center(W),
        "patience!".center(W),
        sep,
        "✂  cut here  ✂".center(W),
    ]
    return "\n".join(lines)


def _get_printer_config_raw():
    with sqlite3.connect(DATABASE) as conn:
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        cursor.execute(
            "SELECT thermal_printer_enabled, printer_interface, printer_usb_vendor, printer_usb_product, "
            "printer_serial_port, printer_serial_baud, printer_network_host, printer_network_port "
            "FROM global_settings WHERE id = 1"
        )
        return dict(cursor.fetchone())


def _open_printer():
    """Instantiate an ESC/POS printer from the saved configuration."""
    cfg = _get_printer_config_raw()
    iface = cfg["printer_interface"] or "usb"
    if iface == "usb":
        from escpos.printer import Usb
        try:
            vendor  = int(cfg["printer_usb_vendor"]  or "0", 0)
            product = int(cfg["printer_usb_product"] or "0", 0)
            return Usb(vendor, product)
        except Exception as exc:
            exc_name = type(exc).__name__
            exc_str  = str(exc)
            if "NoBackendError" in exc_name or "No backend" in exc_str:
                raise RuntimeError(
                    "libusb not found — pyusb cannot talk to the printer on Windows "
                    "without a WinUSB/libusb driver.\n\n"
                    "Fix: Run Zadig (https://zadig.akeo.ie) → select your printer "
                    "(VID 0x28E9 / PID 0x0287) → install WinUSB → retry.\n\n"
                    "Alternative: pair over Bluetooth (SPP) or connect via Network."
                ) from exc
            if "DeviceNotFoundError" in exc_name or "Device not found" in exc_str:
                raise RuntimeError(
                    "USB printer not found (VID/PID mismatch or cable unplugged). "
                    "Check the Vendor ID and Product ID in the printer settings."
                ) from exc
            raise
    elif iface in ("serial", "bluetooth"):
        # Bluetooth SPP creates a virtual serial/COM port — same Serial class handles both
        from escpos.printer import Serial
        return Serial(cfg["printer_serial_port"], baudrate=int(cfg["printer_serial_baud"] or 9600))
    elif iface == "network":
        from escpos.printer import Network
        return Network(cfg["printer_network_host"], port=int(cfg["printer_network_port"] or 9100))
    raise ValueError(f"Unsupported printer interface: {iface}")


def _print_test_page(org_name: str = ""):
    """Print a hardware test page on 30 mm × 30 mm paper."""
    from datetime import datetime as _dt
    p = _open_printer()
    now = _dt.now().strftime("%d %b %y  %H:%M")
    hdr = (org_name.upper() if org_name else "QUEUE SYSTEM")
    # Org name — bold, double-height
    p.set(align='center', bold=True, double_height=True, double_width=False, font='a')
    p.text(hdr + "\n")
    # Timestamp — small font
    p.set(align='center', bold=False, double_height=False, double_width=False, font='b')
    p.text(now + "\n")
    p.set(font='a')
    p.text("─" * 20 + "\n")
    p.text("TEST PRINT\n")
    p.text("─" * 20 + "\n")
    p.set(align='left', font='b')
    p.text("  OK Printer online\n")
    p.text("  OK All systems go\n")
    p.text("\n\n")
    p.cut()


def _print_ticket(group_name: str, ticket_number: int,
                  org_name: str = "", ahead_count: int = 0):
    """Print a queue ticket on 30 mm × 30 mm paper following the spec:
    1) Org Name  – bold, all-caps, double-height
    2) Timestamp – small font (font B)
    3) Space
    4) Queue Number – double-height + double-width (~4× size)
    5) Space
    6) Ahead count
    7) Thank you for your patience!
    """
    from datetime import datetime as _dt
    p = _open_printer()
    now = _dt.now().strftime("%d %b %y  %H:%M")
    hdr = (org_name.upper() if org_name else group_name.upper())

    # 1) Org Name: bold, all-caps, bigger
    p.set(align='center', bold=True, double_height=True, double_width=False, font='a')
    p.text(hdr + "\n")

    # 2) Timestamp: small font
    p.set(align='center', bold=False, double_height=False, double_width=False, font='b')
    p.text(now + "\n")

    # 3) Space
    p.text("\n")

    # 4) Queue Number: huge (double-height + double-width)
    p.set(align='center', bold=True, double_height=True, double_width=True, font='a')
    p.text(f"{ticket_number:03d}\n")

    # 5) Space
    p.set(align='center', bold=False, double_height=False, double_width=False, font='b')
    p.text("\n")

    # 6) How many people are ahead
    if ahead_count == 0:
        p.text("You're next!\n")
    else:
        p.text(f"Ahead of you: {ahead_count}\n")

    # 7) Thank you
    p.text("Thank you for your patience!\n")
    p.text("\n\n")
    p.cut()


# --- THERMAL PRINTER SOCKET EVENTS ---

@sio.event
async def admin_update_printer_config(sid, data):
    if data.get('token') != ADMIN_TOKEN:
        _log_printer_config.warning("Auth failure", sid=sid)
        await sio.emit('auth_error', 'Invalid Token', to=sid)
        return
    iface = str(data.get('printer_interface', 'usb'))
    if iface not in ('usb', 'serial', 'network', 'virtual', 'bluetooth'):
        iface = 'usb'
    with sqlite3.connect(DATABASE) as conn:
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE global_settings SET thermal_printer_enabled=?, printer_interface=?, "
            "printer_usb_vendor=?, printer_usb_product=?, printer_serial_port=?, "
            "printer_serial_baud=?, printer_network_host=?, printer_network_port=? WHERE id=1",
            (
                int(bool(data.get('thermal_printer_enabled', False))),
                iface,
                str(data.get('printer_usb_vendor', '')).strip(),
                str(data.get('printer_usb_product', '')).strip(),
                str(data.get('printer_serial_port', '')).strip(),
                int(data.get('printer_serial_baud') or 9600),
                str(data.get('printer_network_host', '')).strip(),
                int(data.get('printer_network_port') or 9100),
            )
        )
        conn.commit()
    _log_printer_config.info(
        "Printer config saved",
        sid=sid,
        interface=iface,
        enabled=bool(data.get('thermal_printer_enabled', False)),
    )
    await sio.emit('state_update', get_system_state())


@sio.event
async def admin_test_print(sid, data):
    if data.get('token') != ADMIN_TOKEN:
        _log_test_print.warning("Auth failure", sid=sid)
        await sio.emit('auth_error', 'Invalid Token', to=sid)
        return
    _log_test_print.info("Test print requested", sid=sid)
    # Fetch org name for the header
    with sqlite3.connect(DATABASE) as _conn:
        _row = _conn.execute("SELECT org_name FROM global_settings WHERE id=1").fetchone()
        _org = (_row[0] or "") if _row else ""

    # Virtual mode — return a text preview, no hardware needed
    if _get_printer_config_raw().get('printer_interface') == 'virtual':
        preview = _render_test_preview(org_name=_org)
        _log_test_print.info("Virtual test print rendered", sid=sid)
        await sio.emit('printer_result', {'success': True, 'msg': 'Virtual preview generated.', 'preview': preview}, to=sid)
        return
    try:
        await asyncio.get_event_loop().run_in_executor(None, _print_test_page, _org)
        _log_test_print.info("Test print successful", sid=sid)
        await sio.emit('printer_result', {'success': True, 'msg': 'Test page printed successfully.'}, to=sid)
    except Exception as exc:
        _log_test_print.error("Test print failed", sid=sid, error=str(exc))
        await sio.emit('printer_result', {'success': False, 'msg': str(exc)}, to=sid)


@sio.event
async def kiosk_print_ticket(sid, data):
    group_id = data.get('group_id') if data else None
    if group_id is None:
        _log_kiosk_print.warning("Rejected – missing group_id", sid=sid)
        await sio.emit('notification_alert', {'msg': 'Invalid queue group.'}, to=sid)
        return
    group_id = int(group_id)

    cfg = _get_printer_config_raw()
    if not cfg['thermal_printer_enabled']:
        _log_kiosk_print.warning("Rejected – printer disabled", sid=sid, group_id=group_id)
        await sio.emit('notification_alert', {'msg': 'Ticket printing is currently disabled.'}, to=sid)
        return

    with sqlite3.connect(DATABASE) as conn:
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        cursor.execute("UPDATE groups SET last_issued_ticket = last_issued_ticket + 1 WHERE group_id = ?", (group_id,))
        cursor.execute("SELECT last_issued_ticket, group_name FROM groups WHERE group_id = ?", (group_id,))
        row = cursor.fetchone()
        new_ticket, group_name = row[0], row[1]
        org_row = conn.execute("SELECT org_name FROM global_settings WHERE id=1").fetchone()
        org_name = (org_row["org_name"] or "") if org_row else ""
        # How many people are ahead: highest currently-serving number across all
        # counters for this group is the last ticket called; everyone between
        # that and the newly issued number is still waiting.
        cursor.execute(
            "SELECT COALESCE(MAX(current_serving_number), 0) AS mx FROM counters WHERE group_id = ?",
            (group_id,)
        )
        max_serving = cursor.fetchone()["mx"]
        ahead_count = max(0, new_ticket - max_serving - 1)
        conn.commit()

    _log_kiosk_print.info("Ticket number issued", sid=sid, group_id=group_id, group_name=group_name, ticket_number=new_ticket, ahead=ahead_count)
    await sio.emit('state_update', get_system_state())

    # Virtual mode — return a text preview, no hardware needed
    if cfg.get('printer_interface') == 'virtual':
        preview = _render_ticket_preview(group_name, new_ticket, org_name=org_name, ahead_count=ahead_count)
        _log_kiosk_print.info("Virtual ticket preview rendered", sid=sid, group_id=group_id, ticket_number=new_ticket)
        await sio.emit(
            'kiosk_ticket_printed',
            {"your_number": new_ticket, "group_id": group_id, "group_name": group_name, "ahead_count": ahead_count, "print_error": None, "preview": preview},
            to=sid
        )
        return

    print_error = None
    try:
        await asyncio.get_event_loop().run_in_executor(None, _print_ticket, group_name, new_ticket, org_name, ahead_count)
        _log_kiosk_print.info("Ticket printed successfully", sid=sid, group_id=group_id, ticket_number=new_ticket)
    except Exception as exc:
        print_error = str(exc)
        _log_kiosk_print.error("Ticket print failed", sid=sid, group_id=group_id, ticket_number=new_ticket, error=str(exc))

    await sio.emit(
        'kiosk_ticket_printed',
        {"your_number": new_ticket, "group_id": group_id, "group_name": group_name, "print_error": print_error},
        to=sid
    )


app = socketio.ASGIApp(sio, fastapi_app)

if __name__ == '__main__':
    import uvicorn
    uvicorn.run(app, host='0.0.0.0', port=5000)
