#!/usr/bin/env python3
"""Native window (pywebview) on top of the local WASH server."""

import atexit
import os
import socket
import threading
import time
import urllib.request

import webview

from app import app as flask_app

with socket.socket() as _s:  # a free port, so the window never shows somebody else's server
    _s.bind(("127.0.0.1", 0))
    PORT = _s.getsockname()[1]
_ICON = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "icon.icns")


def _serve():
    flask_app.run(host="127.0.0.1", port=PORT, threaded=True, use_reloader=False)


def _wait_up(url, timeout=15.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            urllib.request.urlopen(url, timeout=0.5)
            return True
        except Exception:
            time.sleep(0.1)
    return False


def _apply_branding():
    try:
        from Foundation import NSBundle
        info = NSBundle.mainBundle().infoDictionary()
        if info is not None:
            info["CFBundleName"] = "WASH."
    except Exception:
        pass
    try:
        from AppKit import NSApplication, NSImage
        if os.path.exists(_ICON):
            img = NSImage.alloc().initByReferencingFile_(_ICON)
            NSApplication.sharedApplication().setApplicationIconImage_(img)
    except Exception:
        pass


def _clean_up_on_quit():
    """Cmd+Q ends the process without Python's own exit handlers, so call them here."""
    from AppKit import NSApplicationWillTerminateNotification
    from Foundation import NSNotificationCenter
    NSNotificationCenter.defaultCenter().addObserverForName_object_queue_usingBlock_(
        NSApplicationWillTerminateNotification, None, None, lambda _: atexit._run_exitfuncs())


def main():
    url = f"http://127.0.0.1:{PORT}/"
    threading.Thread(target=_serve, daemon=True).start()
    if not _wait_up(url):
        raise SystemExit("The local server did not start")
    _apply_branding()
    _clean_up_on_quit()
    webview.create_window("WASH.", url, width=920, height=860, min_size=(640, 640))
    webview.start()


if __name__ == "__main__":
    main()
