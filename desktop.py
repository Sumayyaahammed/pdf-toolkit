"""PDF Toolkit as a desktop app: the same web app shown in its own window."""
import os
import sys
import threading

# A windowed .exe has no console, so give libraries somewhere to print.
for stream in ("stdout", "stderr"):
    if getattr(sys, stream) is None:
        setattr(sys, stream, open(os.devnull, "w"))
os.environ.pop("APP_PASSWORD", None)        # no sign-in needed on your own PC

import webview
from werkzeug.serving import make_server

from app import app


def main():
    # 127.0.0.1 = this PC only; port 0 = any free port
    server = make_server("127.0.0.1", 0, app, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    webview.settings["ALLOW_DOWNLOADS"] = True      # needed for "Save PDF"
    webview.create_window("PDF Toolkit", f"http://127.0.0.1:{server.server_port}/",
                          width=1300, height=850, min_size=(900, 600),
                          confirm_close=True)
    webview.start()
    server.shutdown()


if __name__ == "__main__":
    main()