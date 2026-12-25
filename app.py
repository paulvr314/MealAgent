#!/usr/bin/env python3
"""
app.py — Local web UI for MealAgent.

Run: python app.py            (opens http://127.0.0.1:8765 in your browser)
     python app.py --port 9000 --no-browser

A thin layer over the same functions the CLIs use: no state of its own, no
framework, reachable only from this computer. The page loads GET /api/state
and every action is a POST that answers with the new state.

Two rules this file must keep:
  * Reading state never writes. In particular it never rebuilds the shopping
    list, because rebuilding clears confirmed_at.
  * Nothing here edits meal_plan.json; feedback.py uses its modification date
    as planned_on.
"""

import argparse
import ctypes
import http.client
import json
import os
import subprocess
import sys
import threading
import traceback
import urllib.request
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import anthropic
from pydantic import ValidationError

import api_key
import feedback
import meal_planner
import order
import pantry
import paths
import preferences
import shopping_list
from errors import MealAgentError

UI_DIR = paths.CODE_DIR / "ui"
STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
}
MAX_BODY = 1_000_000  # an order posts every search result at once

# Held for every state read and write, so requests can't interleave.
# Never held during the API call: that would freeze the page.
_lock = threading.Lock()


class Generation:
    """The background planner run. Fields are guarded by _lock."""
    running = False
    error: str | None = None


class Matching:
    """The background product-matching run. Fields are guarded by _lock."""
    running = False
    error: str | None = None


# ---------------------------------------------------------------------------
# State
# ---------------------------------------------------------------------------

def _load_current_list() -> dict | None:
    """The saved shopping list, if it was built from the current meal plan."""
    path, plan_path = shopping_list.SHOPPING_LIST_FILE, feedback.MEAL_PLAN_FILE
    if not path.exists() or not plan_path.exists():
        return None
    saved = json.loads(path.read_text(encoding="utf-8"))
    if Path(saved.get("plan", "")) != plan_path.resolve():
        return None  # built with --plan from some other file
    # generated_at has whole seconds, so compare against a truncated mtime.
    generated = datetime.fromisoformat(saved["generated_at"]).timestamp()
    return saved if generated >= int(plan_path.stat().st_mtime) else None


def _plan_warnings(plan: dict) -> list[str]:
    try:
        meals = {k: v for k, v in plan.items() if k != "order"}
        return meal_planner.plan_warnings(
            meal_planner.MealPlan.model_validate(meals), plan.get("order"))
    except ValidationError:
        return []  # plan predates the current schema


def build_state() -> dict:
    """Everything the page shows. Read-only. Call with _lock held."""
    plan_path = feedback.MEAL_PLAN_FILE
    history = feedback.load_feedback(feedback.FEEDBACK_FILE)

    plan, recorded = None, False
    if plan_path.exists():
        plan = feedback.load_meal_plan(plan_path)
        recorded = feedback.already_recorded(history, feedback.build_entry(plan))
    current_list = _load_current_list()

    if plan is None or recorded:
        next_step = "plan"
    elif current_list is None:
        next_step = "shop"
    elif not current_list.get("confirmed_at"):
        next_step = "confirm"
    else:
        next_step = "feedback"

    return {
        "plan": plan,
        "planned_on": feedback.plan_date(plan_path) if plan else None,
        "warnings": _plan_warnings(plan) if plan else [],
        "recorded": recorded,
        "list": current_list,
        "next": next_step,
        "pantry": pantry.load_pantry(),
        "categories": sorted(pantry.KNOWN_CATEGORIES),
        "orders": history["orders"],
        "profile": preferences.load().model_dump(mode="json"),
        "models": [{"id": id, "name": name, "input": cost_in, "output": cost_out}
                   for id, (name, cost_in, cost_out) in preferences.MODELS.items()],
        "profile_saved": preferences.PROFILE_FILE.exists(),
        "example": preferences.example().model_dump(mode="json"),
        "common_staples": pantry.common_staples(),
        "has_key": api_key.exists(),
        "extension_dir": str(paths.CODE_DIR / "extension"),
        "generating": Generation.running,
        "generation_error": Generation.error,
        "order": order.view(current_list),
        "searches": order.searches(current_list) if current_list else [],
        "matching": Matching.running,
        "matching_error": Matching.error,
    }


# ---------------------------------------------------------------------------
# Actions — each is called with _lock held
# ---------------------------------------------------------------------------

def _text(body: dict, key: str) -> str:
    value = body.get(key)
    if not isinstance(value, str):
        raise MealAgentError(f"'{key}' must be text.")
    return value


def _require_idle() -> None:
    if Generation.running:
        raise MealAgentError("A plan is being generated. Wait for it to finish.")
    if Matching.running:
        raise MealAgentError("Products are being matched. Wait for that to finish.")


def _error_from(work, what: str) -> str | None:
    """Run work(); return a message for the page if it fails."""
    try:
        work()
    except MealAgentError as e:
        if e.detail:
            print(e.detail, file=sys.stderr)
        return str(e)
    except anthropic.APIConnectionError:
        return "Couldn't reach the Claude API. Check your internet connection."
    except anthropic.AuthenticationError:
        return "The Claude API rejected the key. Replace it on the Preferences tab."
    except Exception as e:  # the page must hear about any failure
        traceback.print_exc()
        return f"{what} failed: {e}"
    return None


def _run_generation(brief: dict, force: bool) -> None:
    error = _error_from(
        lambda: meal_planner.generate_plan(brief, force=force), "Plan generation")
    with _lock:
        Generation.running = False
        Generation.error = error


def do_plan(body: dict) -> None:
    _require_idle()
    force = body.get("force") is True
    if not force:
        meal_planner.check_previous_plan_recorded()
    counts = body.get("counts")
    if counts is not None and not isinstance(counts, dict):
        raise MealAgentError("'counts' must be an object.")
    brief = preferences.make_brief(
        preferences.load(), body.get("days"), counts, body.get("note", ""))
    Generation.running, Generation.error = True, None
    # Not a daemon: Ctrl-C waits for the call rather than discarding a paid plan.
    threading.Thread(target=_run_generation, args=(brief, force)).start()


def do_list(body: dict) -> None:
    _require_idle()
    current = _load_current_list()
    if current and current.get("confirmed_at"):
        raise MealAgentError("This list is already confirmed; rebuilding would undo that.")
    shopping_list.build_and_save(
        feedback.MEAL_PLAN_FILE, shopping_list.SHOPPING_LIST_FILE)


def do_confirm(body: dict) -> None:
    _require_idle()
    if _load_current_list() is None:
        raise MealAgentError("There's no shopping list for the current plan. Build it first.")
    shopping_list.confirm_list(shopping_list.SHOPPING_LIST_FILE)


def do_feedback(body: dict) -> None:
    _require_idle()
    text = _text(body, "text")
    plan = feedback.load_meal_plan(feedback.MEAL_PLAN_FILE)
    history = feedback.load_feedback(feedback.FEEDBACK_FILE)
    if feedback.already_recorded(history, feedback.build_entry(plan)):
        raise MealAgentError("This order is already recorded.")
    feedback.record_order(feedback.MEAL_PLAN_FILE, feedback.FEEDBACK_FILE, text)


def do_preferences(body: dict) -> None:
    _require_idle()
    preferences.save(body.get("profile"))


def do_setup(body: dict) -> None:
    """Finish the welcome page. The profile goes last: it ends the welcome."""
    _require_idle()
    if preferences.PROFILE_FILE.exists():
        raise MealAgentError("MealAgent is already set up. Use the Preferences tab.")
    in_stock = body.get("in_stock")
    if not isinstance(in_stock, list) or not all(isinstance(n, str) for n in in_stock):
        raise MealAgentError("'in_stock' must be a list of names.")
    preferences.check(body.get("profile"))
    pantry.start(in_stock)
    preferences.save(body.get("profile"))


def do_key(body: dict) -> None:
    _require_idle()
    api_key.save(body["key"])


def do_quit(body: dict) -> None:
    _require_idle()  # a paid call would be lost


def do_pantry_set(body: dict) -> None:
    name, status = _text(body, "name"), body.get("status")
    if status not in ("have", "out"):
        raise MealAgentError("Status must be 'have' or 'out'.")
    mark = pantry.mark_in_stock if status == "have" else pantry.mark_out
    updated, _ = mark([name])
    if not updated:
        raise MealAgentError(f"'{name}' is no longer in the pantry.")


def do_pantry_add(body: dict) -> None:
    pantry.add_item(_text(body, "name"), _text(body, "category"))


def do_pantry_remove(body: dict) -> None:
    pantry.remove_item(_text(body, "name"))


def _open_list() -> dict:
    """The current list, if it can still be ordered from."""
    current = _load_current_list()
    if current is None:
        raise MealAgentError("There's no shopping list for the current plan. Build it first.")
    if current.get("confirmed_at"):
        raise MealAgentError("This order is already confirmed.")
    return current


def _run_matching(current: dict, results: list) -> None:
    def work():
        lines = order.build_lines(current, results)
        with _lock:
            order.save_lines(current, lines)
    error = _error_from(work, "Product matching")
    with _lock:
        Matching.running = False
        Matching.error = error


def do_order_match(body: dict) -> None:
    _require_idle()
    current = _open_list()
    results = body.get("results")
    if not isinstance(results, list) or not results:
        raise MealAgentError("There are no search results to match.")
    Matching.running, Matching.error = True, None
    threading.Thread(target=_run_matching, args=(current, results)).start()


def do_order_line(body: dict) -> None:
    order.edit_line(_open_list(), body)


def do_order_result(body: dict) -> None:
    order.record_result(_open_list(), body)


def do_order_restart(body: dict) -> None:
    order.restart(_open_list())


def do_order_cleared(body: dict) -> None:
    order.record_cleared(_open_list(), body)


def do_order_done(body: dict) -> None:
    order.finish(_open_list())


def do_order_discard(body: dict) -> None:
    _require_idle()
    order.discard()


def do_order_debug(body: dict) -> None:
    order.save_debug(body)


# Slow checks that run before the lock is taken, and may tidy the body.
BEFORE = {
    "/api/key": lambda body: {"key": api_key.check(body.get("key"))},
}

ACTIONS = {
    "/api/setup": do_setup,
    "/api/key": do_key,
    "/api/quit": do_quit,
    "/api/order/match": do_order_match,
    "/api/order/line": do_order_line,
    "/api/order/result": do_order_result,
    "/api/order/restart": do_order_restart,
    "/api/order/cleared": do_order_cleared,
    "/api/order/done": do_order_done,
    "/api/order/discard": do_order_discard,
    "/api/order/debug": do_order_debug,
    "/api/plan": do_plan,
    "/api/list": do_list,
    "/api/confirm": do_confirm,
    "/api/feedback": do_feedback,
    "/api/preferences": do_preferences,
    "/api/pantry/set": do_pantry_set,
    "/api/pantry/add": do_pantry_add,
    "/api/pantry/remove": do_pantry_remove,
}


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if not self._host_ok():
            return self._json(403, {"error": "Forbidden."})
        path = self.path.split("?")[0]
        if path == "/api/state":
            return self._respond_with_state()
        if path not in STATIC:
            return self._json(404, {"error": "Not found."})
        filename, content_type = STATIC[path]
        self._send(200, (UI_DIR / filename).read_bytes(), content_type)

    def do_POST(self) -> None:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if not 0 <= length <= MAX_BODY:
            return self._json(413, {"error": "Request too large."})
        raw = self.rfile.read(length)

        if not (self._host_ok() and self._origin_ok()):
            return self._json(403, {"error": "Forbidden."})
        if self.headers.get_content_type() != "application/json":
            return self._json(415, {"error": "Expected JSON."})
        action = ACTIONS.get(self.path)
        if action is None:
            return self._json(404, {"error": "Not found."})
        try:
            body = json.loads(raw or b"{}")
        except ValueError:
            body = None
        if not isinstance(body, dict):
            return self._json(400, {"error": "Expected a JSON object."})
        done = self._respond_with_state(action, body, BEFORE.get(self.path))
        if done and self.path == "/api/quit":
            # shutdown() waits for serve_forever, so it needs its own thread.
            threading.Thread(target=self.server.shutdown).start()

    def _respond_with_state(self, action=None, body=None, before=None) -> bool:
        try:
            if before:
                body = before(body)
            with _lock:
                if action:
                    action(body)
                state = build_state()
        except MealAgentError as e:
            self._json(409, {"error": str(e)})
            return False
        except Exception as e:
            traceback.print_exc()
            self._json(500, {"error": f"Something went wrong: {e}"})
            return False
        self._json(200, state)
        return True

    # Any website can send requests to 127.0.0.1 from the user's browser.
    # The Host check stops DNS rebinding; the Origin check (plus requiring
    # application/json) stops cross-site POSTs.
    def _allowed_hosts(self) -> set[str]:
        port = self.server.server_address[1]
        return {f"127.0.0.1:{port}", f"localhost:{port}"}

    def _host_ok(self) -> bool:
        return self.headers.get("Host") in self._allowed_hosts()

    def _origin_ok(self) -> bool:
        origin = self.headers.get("Origin")
        return origin is None or origin in {f"http://{h}" for h in self._allowed_hosts()}

    def _json(self, status: int, data: dict) -> None:
        self._send(status, json.dumps(data, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def _send(self, status: int, content: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(content)

    def log_message(self, format, *args) -> None:
        pass  # failures are printed as tracebacks; routine requests are noise


class Server(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows, SO_REUSEADDR would let two copies share the port silently.
    allow_reuse_address = os.name != "nt"


def _chrome() -> str | None:
    """Chrome's path on Windows. The cart extension only works there."""
    if sys.platform != "win32":
        return None
    import winreg
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            path = winreg.QueryValue(
                root, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe")
        except OSError:
            continue
        if path and Path(path).exists():
            return path
    return None


def open_page(url: str) -> None:
    chrome = _chrome()
    if chrome:
        try:
            subprocess.Popen([chrome, url])
            return
        except OSError:
            pass  # fall back to the default browser
    webbrowser.open(url)


def _already_running(url: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=3) as page:
            return b"<title>MealAgent</title>" in page.read(5000)
    except (OSError, http.client.HTTPException):
        return False


def _fail(message: str) -> None:
    print(f"[error] {message}")
    if paths.FROZEN:  # there's no terminal to read it in
        ctypes.windll.user32.MessageBoxW(None, message, "MealAgent", 0x10)
    sys.exit(1)


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="app.py", description="Open the MealAgent UI in your browser.")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true",
                        help="Don't open a browser tab")
    args = parser.parse_args()

    if sys.stdout is None or sys.stderr is None:  # the installed app has no terminal
        sys.stdout = sys.stderr = open(
            paths.DATA_DIR / "mealagent.log", "a", encoding="utf-8", buffering=1)
        print(f"\n--- {datetime.now():%Y-%m-%d %H:%M} MealAgent {paths.VERSION}")

    # A legacy Windows code page must not turn a log line into a failed plan.
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(errors="replace")

    url = f"http://127.0.0.1:{args.port}"
    try:
        server = Server(("127.0.0.1", args.port), Handler)
    except OSError as e:
        if _already_running(url):
            print(f"MealAgent is already running at {url}")
            if not args.no_browser:
                open_page(url)
            return
        _fail(f"MealAgent can't start because another program is using port {args.port}. "
              f"Restart your computer and try again.\n\n({e})")

    print(f"MealAgent is running at {url}  (Ctrl-C to stop)")
    if not args.no_browser:
        open_page(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        if Generation.running or Matching.running:
            print("Waiting for the running Claude call to finish...")


if __name__ == "__main__":
    main()
